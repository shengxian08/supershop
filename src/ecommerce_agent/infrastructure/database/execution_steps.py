import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.execution.models import (
    MAX_PAGE_BYTES,
    MAX_RUN_DISPLAY_BYTES,
    StepDisplay,
    StepEvent,
    StepPage,
    StepView,
    display_cost,
)
from ecommerce_agent.execution.projection import tool_access
from ecommerce_agent.infrastructure.database.execution_models import ExecutionStepRow
from ecommerce_agent.infrastructure.database.models import AgentRunRow, CatalogMembershipRow
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import SessionOwner


def _error(
    code: SessionStoreErrorCode = SessionStoreErrorCode.STORAGE_UNAVAILABLE,
) -> SessionStoreError:
    return SessionStoreError(code)


class PostgresStepStore:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._factory.begin() as session:
                await session.execute(text("SET LOCAL lock_timeout = '5s'"))
                await session.execute(text("SET LOCAL statement_timeout = '5s'"))
                yield session
        except (SQLAlchemyError, OSError, ValidationError):
            raise _error() from None

    async def _run(
        self, session: AsyncSession, owner: SessionOwner, run_id: UUID, *, write: bool
    ) -> AgentRunRow:
        run = await session.scalar(
            select(AgentRunRow)
            .where(
                AgentRunRow.tenant_id == owner.tenant_id,
                AgentRunRow.id == run_id,
                AgentRunRow.customer_id == owner.customer_id,
                AgentRunRow.actor_subject == owner.subject,
            )
            .with_for_update(read=not write)
        )
        if run is None:
            raise _error(SessionStoreErrorCode.SESSION_NOT_FOUND)
        return run

    async def record(
        self, owner: SessionOwner, run_id: UUID, event: StepEvent, claim_token: UUID | None = None
    ) -> None:
        async with self._transaction() as session:
            run = await self._run(session, owner, run_id, write=True)
            now = cast(datetime, await session.scalar(select(func.clock_timestamp())))
            if (
                run.status != "running"
                or run.cancel_requested
                or run.execution_deadline_at <= now
                or (
                    run.durable_message is not None
                    and (claim_token is None or claim_token != run.claim_token)
                )
                or (run.durable_message is None and claim_token is not None)
            ):
                raise _error(SessionStoreErrorCode.REQUEST_CONFLICT)
            row = await session.get(ExecutionStepRow, (owner.tenant_id, run_id, event.sequence))
            fingerprint = hashlib.sha256(event.model_dump_json().encode("utf-8")).hexdigest()
            if event.status == "running":
                if row is not None:
                    if row.status != "running" or row.start_fingerprint != fingerprint:
                        raise _error(SessionStoreErrorCode.REQUEST_CONFLICT)
                    return
                latest = await session.scalar(
                    select(ExecutionStepRow)
                    .where(
                        ExecutionStepRow.tenant_id == owner.tenant_id,
                        ExecutionStepRow.run_id == run_id,
                    )
                    .order_by(ExecutionStepRow.sequence.desc())
                    .limit(1)
                )
                if latest is not None and (
                    latest.sequence >= event.sequence or latest.status == "running"
                ):
                    raise _error(SessionStoreErrorCode.REQUEST_CONFLICT)
                row = ExecutionStepRow(
                    tenant_id=owner.tenant_id,
                    run_id=run_id,
                    sequence=event.sequence,
                    model_step=event.model_step,
                    kind=event.kind,
                    tool_name=event.tool_name,
                    access=tool_access(event.tool_name),
                    status="running",
                    started_at=now,
                    display={},
                    content_bytes=0,
                    start_fingerprint=fingerprint,
                )
                session.add(row)
            else:
                if row is None or (row.kind, row.model_step, row.tool_name) != (
                    event.kind,
                    event.model_step,
                    event.tool_name,
                ):
                    raise _error(SessionStoreErrorCode.REQUEST_CONFLICT)
                if row.status != "running":
                    if row.finish_fingerprint != fingerprint:
                        raise _error(SessionStoreErrorCode.REQUEST_CONFLICT)
                    return
                row.status, row.duration_ms, row.error = (
                    event.status,
                    event.duration_ms,
                    event.error,
                )
                row.completed_at, row.finish_fingerprint = max(now, row.started_at), fingerprint
            display = event.display
            previous = row.content_bytes
            remaining = MAX_RUN_DISPLAY_BYTES - run.step_content_bytes + previous
            if display_cost(display) > remaining:
                display = StepDisplay(truncated=True)
            row.display = display.model_dump(mode="json")
            row.content_bytes = display_cost(display)
            run.step_content_bytes += row.content_bytes - previous

    async def read(self, owner: SessionOwner, run_id: UUID, after: int = 0) -> StepPage:
        if type(after) is not int or not 0 <= after <= 2000:
            raise ValueError("Invalid step cursor")
        async with self._transaction() as session:
            run = await self._run(session, owner, run_id, write=False)
            membership = await session.scalar(
                select(CatalogMembershipRow)
                .where(
                    CatalogMembershipRow.tenant_id == owner.tenant_id,
                    CatalogMembershipRow.customer_id == owner.customer_id,
                    CatalogMembershipRow.actor_subject == owner.subject,
                )
                .with_for_update(read=True)
            )
            role = membership.role if membership and membership.is_active else None
            access = ["customer"]
            if role in {"catalog_editor", "catalog_manager"}:
                access.append("catalog")
            if role == "catalog_manager":
                access.append("manager")
            now = cast(datetime, await session.scalar(select(func.clock_timestamp())))
            status = (
                "interrupted"
                if run.status == "running" and run.execution_deadline_at <= now
                else run.status
            )
            rows = (
                await session.scalars(
                    select(ExecutionStepRow)
                    .where(
                        ExecutionStepRow.tenant_id == owner.tenant_id,
                        ExecutionStepRow.run_id == run_id,
                        ExecutionStepRow.sequence > after,
                        ExecutionStepRow.access.in_(access),
                    )
                    .order_by(ExecutionStepRow.sequence)
                    .limit(21)
                )
            ).all()
            items: list[StepView] = []
            budget = 1024
            for row in rows[:20]:
                interrupted = row.status == "running" and status != "running"
                completed = (run.completed_at or now) if interrupted else row.completed_at
                duration = (
                    max(
                        0,
                        min(86_400_000, round((completed - row.started_at).total_seconds() * 1000)),
                    )
                    if interrupted and completed
                    else row.duration_ms
                )
                view = StepView.model_validate(
                    dict(
                        sequence=row.sequence,
                        model_step=row.model_step,
                        kind=row.kind,
                        tool_name=row.tool_name,
                        status="interrupted" if interrupted else row.status,
                        started_at=row.started_at,
                        completed_at=completed,
                        duration_ms=duration,
                        error="interrupted" if interrupted else row.error,
                        display=row.display,
                    )
                )
                cost = len(view.model_dump_json().encode("utf-8")) + 1
                if budget + cost > MAX_PAGE_BYTES:
                    break
                items.append(view)
                budget += cost
            more = len(items) < len(rows)
            return StepPage.model_validate(
                dict(
                    run_id=run_id,
                    run_status=status,
                    access_role=role,
                    items=items,
                    has_more=more,
                    next_after=items[-1].sequence if more and items else None,
                )
            )
