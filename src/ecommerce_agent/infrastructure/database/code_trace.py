"""Owner-scoped append-only trace journal; never participates in business transactions."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.execution.trace import TraceObservation, trace_observer
from ecommerce_agent.infrastructure.database.execution_models import CodeTraceRow
from ecommerce_agent.infrastructure.database.models import AgentRunRow
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import SessionOwner

MAX_EVENTS = 512


class TraceJournal:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory = factory
        self.recording_errors: set[UUID] = set()

    async def _run(
        self, session: AsyncSession, owner: SessionOwner, request_id: UUID, *, lock: bool = False
    ) -> AgentRunRow | None:
        statement = select(AgentRunRow).where(
            AgentRunRow.tenant_id == owner.tenant_id,
            AgentRunRow.customer_id == owner.customer_id,
            AgentRunRow.actor_subject == owner.subject,
            AgentRunRow.client_request_id == request_id,
        )
        if lock:
            statement = statement.with_for_update()
        return cast(AgentRunRow | None, await session.scalar(statement))

    async def append(
        self, owner: SessionOwner, request_id: UUID, events: list[TraceObservation]
    ) -> bool:
        async with self.factory.begin() as session:
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            await session.execute(text("SET LOCAL statement_timeout = '2s'"))
            run = await self._run(session, owner, request_id, lock=True)
            if run is None:
                return False
            latest = cast(
                int,
                await session.scalar(
                    select(func.coalesce(func.max(CodeTraceRow.sequence), 0)).where(
                        CodeTraceRow.tenant_id == owner.tenant_id,
                        CodeTraceRow.run_id == run.id,
                    )
                ),
            )
            recorded = (
                await session.execute(
                    select(
                        CodeTraceRow.payload["span_id"].astext,
                        CodeTraceRow.payload["phase"].astext,
                    ).where(
                        CodeTraceRow.tenant_id == owner.tenant_id, CodeTraceRow.run_id == run.id
                    )
                )
            ).all()
            existing = {(str(row[0]), str(row[1])) for row in recorded}
            fresh = []
            for event in events:
                key = (str(event.span_id), event.phase)
                if key not in existing:
                    fresh.append(event)
                    existing.add(key)
            for number, event in enumerate(fresh[: MAX_EVENTS - latest], latest + 1):
                session.add(
                    CodeTraceRow(
                        tenant_id=owner.tenant_id,
                        run_id=run.id,
                        sequence=number,
                        payload=event.model_dump(mode="json"),
                    )
                )
            return True

    @asynccontextmanager
    async def capture(self, owner: SessionOwner, request_id: UUID) -> AsyncIterator[None]:
        pending: list[TraceObservation] = []

        async def record(event: TraceObservation) -> None:
            if len(pending) < 64:
                pending.append(event)
            try:
                if await self.append(owner, request_id, pending):
                    pending.clear()
            except asyncio.CancelledError:
                raise
            except Exception:
                if len(self.recording_errors) >= 256:
                    self.recording_errors.pop()
                self.recording_errors.add(request_id)

        token = trace_observer.set(record)
        try:
            yield
        finally:
            trace_observer.reset(token)

    async def read(
        self, owner: SessionOwner, request_id: UUID, after: int = 0
    ) -> dict[str, object]:
        async with self.factory() as session:
            run = await self._run(session, owner, request_id)
            if run is None:
                raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
            rows = list(
                (
                    await session.scalars(
                        select(CodeTraceRow)
                        .where(
                            CodeTraceRow.tenant_id == owner.tenant_id,
                            CodeTraceRow.run_id == run.id,
                            CodeTraceRow.sequence > after,
                        )
                        .order_by(CodeTraceRow.sequence)
                        .limit(65)
                    )
                ).all()
            )
            items = [{"sequence": row.sequence, **row.payload} for row in rows[:64]]
            lifecycle = (
                await session.execute(
                    select(
                        CodeTraceRow.sequence,
                        CodeTraceRow.payload["span_id"].astext,
                        CodeTraceRow.payload["phase"].astext,
                        CodeTraceRow.payload["node"].astext,
                        CodeTraceRow.payload["parent_id"].astext,
                    ).where(
                        CodeTraceRow.tenant_id == owner.tenant_id, CodeTraceRow.run_id == run.id
                    )
                )
            ).all()
            latest = max((sequence for sequence, *_ in lifecycle), default=0)
            entered = {span for _, span, phase, _, _ in lifecycle if phase == "enter"}
            finished = {span for _, span, phase, _, _ in lifecycle if phase != "enter"}
            worker_finished = any(
                node == "worker" and parent is None and phase != "enter"
                for _, _, phase, node, parent in lifecycle
            )
            worker_started = any(node == "worker" for _, _, _, node, _ in lifecycle)
            return {
                "version": 1,
                "client_request_id": str(request_id),
                "run_id": str(run.id),
                "session_id": str(run.session_id),
                "status": run.status,
                "events": items,
                "last_sequence": latest,
                "has_more": len(rows) > 64,
                "truncated": latest >= MAX_EVENTS,
                "recording_error": request_id in self.recording_errors,
                "trace_complete": entered <= finished
                and (worker_finished or (run.status == "interrupted" and not worker_started)),
            }

    async def event(self, owner: SessionOwner, request_id: UUID, sequence: int) -> TraceObservation:
        async with self.factory() as session:
            run = await self._run(session, owner, request_id)
            row = (
                None
                if run is None
                else await session.get(CodeTraceRow, (owner.tenant_id, run.id, sequence))
            )
            if row is None:
                raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
            return TraceObservation.model_validate(row.payload)
