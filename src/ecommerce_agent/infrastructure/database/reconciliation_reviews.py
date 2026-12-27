"""Versioned human investigation, with no channel, order, payment or inventory writes."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.commerce.reconciliation_reviews import (
    ReviewDetail,
    ReviewError,
    ReviewEvent,
    ReviewEventPage,
    ReviewFilter,
    ReviewItem,
    ReviewQueue,
    ReviewReceipt,
    ReviewState,
    ReviewView,
    SubmitReview,
    transition,
)
from ecommerce_agent.commerce.reconciliations import ReconciliationEntry
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository, _digest
from ecommerce_agent.infrastructure.database.reconciliation_models import (
    ReconciliationEntryRow,
    ReconciliationRow,
)
from ecommerce_agent.infrastructure.database.reconciliation_review_models import (
    ReconciliationReviewCaseRow as Case,
)
from ecommerce_agent.infrastructure.database.reconciliation_review_models import (
    ReconciliationReviewEventRow as Event,
)


def _review(case: Case | None) -> ReviewView:
    return ReviewView.model_validate(
        dict(
            case_id=case.id if case else None,
            state=case.state if case else "unreviewed",
            version=case.version if case else 0,
            created_at=case.created_at if case else None,
            updated_at=case.updated_at if case else None,
        )
    )


def _event(row: Event) -> ReviewEvent:
    return ReviewEvent.model_validate(
        {name: getattr(row, name) for name in ReviewEvent.model_fields}
    )


def _item(report: ReconciliationRow, row: ReconciliationEntryRow, case: Case | None) -> ReviewItem:
    entry = ReconciliationEntry.model_validate(row.snapshot)
    if entry.ordinal != row.ordinal or entry.issue != row.issue:
        raise ReviewError("BILL_REVIEW_STORAGE_UNAVAILABLE")
    return ReviewItem(
        reconciliation_id=report.id, bill_date=report.bill_date, entry=entry, review=_review(case)
    )


class PostgresReconciliationReviewRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory, self._db = factory, PostgresPurchasingRepository(factory)

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._factory.begin() as session:
                await session.execute(text("SET LOCAL lock_timeout = '3s'"))
                await session.execute(text("SET LOCAL statement_timeout = '10s'"))
                yield session
        except (SQLAlchemyError, ValidationError, OSError):
            raise ReviewError("BILL_REVIEW_STORAGE_UNAVAILABLE") from None

    async def _entry(
        self,
        session: AsyncSession,
        who: PurchaseScope,
        report_id: UUID,
        ordinal: int,
        *,
        lock: bool = False,
    ) -> tuple[ReconciliationRow, ReconciliationEntryRow]:
        if type(ordinal) is not int or not 1 <= ordinal <= 40_000:
            raise ReviewError("BILL_REVIEW_INVALID")
        report = await session.get(ReconciliationRow, (who.tenant_id, report_id))
        if report is None or report.state != "succeeded":
            raise PurchaseError("PURCHASE_NOT_FOUND")
        entry = await session.get(
            ReconciliationEntryRow,
            (who.tenant_id, report_id, ordinal),
            with_for_update=True if lock else None,
        )
        if entry is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        if entry.issue == "matched":
            raise ReviewError("BILL_REVIEW_INVALID")
        return report, entry

    async def _case(
        self,
        session: AsyncSession,
        who: PurchaseScope,
        report_id: UUID,
        ordinal: int,
        *,
        write: bool = False,
    ) -> Case | None:
        return cast(
            Case | None,
            await session.scalar(
                select(Case)
                .where(
                    Case.tenant_id == who.tenant_id,
                    Case.reconciliation_id == report_id,
                    Case.ordinal == ordinal,
                )
                .with_for_update(read=not write)
                .execution_options(populate_existing=True)
            ),
        )

    async def _events(
        self, session: AsyncSession, tenant: UUID, case: Case | None, cursor: int | None = None
    ) -> ReviewEventPage:
        if cursor is not None and (type(cursor) is not int or not 1 <= cursor <= 100):
            raise ReviewError("BILL_REVIEW_INVALID")
        if case is None:
            return ReviewEventPage(items=(), has_more=False, next_cursor=None)
        query = select(Event).where(Event.tenant_id == tenant, Event.case_id == case.id)
        if cursor is not None:
            query = query.where(Event.version < cursor)
        events = list(await session.scalars(query.order_by(Event.version.desc()).limit(21)))
        return ReviewEventPage(
            items=tuple(_event(event) for event in events[:20]),
            has_more=len(events) > 20,
            next_cursor=events[19].version if len(events) > 20 else None,
        )

    async def _detail(
        self, session: AsyncSession, who: PurchaseScope, report_id: UUID, ordinal: int
    ) -> ReviewDetail:
        report, entry = await self._entry(session, who, report_id, ordinal)
        case = await self._case(session, who, report_id, ordinal)
        history = await self._events(session, who.tenant_id, case)
        return ReviewDetail(
            item=_item(report, entry, case),
            events=history.items,
            has_more=history.has_more,
            next_cursor=history.next_cursor,
        )

    async def detail(self, who: PurchaseScope, report_id: UUID, ordinal: int) -> ReviewDetail:
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            return await self._detail(session, who, report_id, ordinal)

    async def events(
        self, who: PurchaseScope, report_id: UUID, ordinal: int, cursor: int | None = None
    ) -> ReviewEventPage:
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            await self._entry(session, who, report_id, ordinal)
            case = await self._case(session, who, report_id, ordinal)
            return await self._events(session, who.tenant_id, case, cursor)

    async def _request(
        self, session: AsyncSession, who: PurchaseScope, request_id: UUID
    ) -> Event | None:
        return cast(
            Event | None,
            await session.scalar(
                select(Event).where(
                    Event.tenant_id == who.tenant_id,
                    Event.customer_id == who.customer_id,
                    Event.actor_subject == who.subject,
                    Event.client_request_id == request_id,
                )
            ),
        )

    async def _receipt(
        self, session: AsyncSession, who: PurchaseScope, event: Event, *, replayed: bool
    ) -> ReviewReceipt:
        case = await session.get(Case, (who.tenant_id, event.case_id))
        if case is None:
            raise ReviewError("BILL_REVIEW_STORAGE_UNAVAILABLE")
        current = await self._detail(session, who, case.reconciliation_id, case.ordinal)
        return ReviewReceipt(event=_event(event), current=current, replayed=replayed)

    async def recover(self, who: PurchaseScope, request_id: UUID) -> ReviewReceipt:
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            event = await self._request(session, who, request_id)
            if event is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            return await self._receipt(session, who, event, replayed=True)

    async def act(
        self, who: PurchaseScope, report_id: UUID, ordinal: int, input: SubmitReview, trace_id: UUID
    ) -> ReviewReceipt:
        fingerprint = _digest(
            [str(report_id), ordinal, input.expected_version, input.action, input.note]
        )
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": "bill-review:" + str(who.tenant_id)},
            )
            old = await self._request(session, who, input.client_request_id)
            if old is not None:
                if old.request_fingerprint != fingerprint:
                    raise ReviewError("BILL_REVIEW_CONFLICT")
                return await self._receipt(session, who, old, replayed=True)
            await self._entry(session, who, report_id, ordinal, lock=True)
            case = await self._case(session, who, report_id, ordinal, write=True)
            version = case.version if case else 0
            if input.expected_version != version:
                raise ReviewError("BILL_REVIEW_CONFLICT")
            before = cast(ReviewState, case.state if case else "unreviewed")
            after = transition(before, input.action)
            if (
                version >= 100
                or cast(
                    int,
                    await session.scalar(
                        select(func.count())
                        .select_from(Event)
                        .where(Event.tenant_id == who.tenant_id)
                    ),
                )
                >= 1_000_000
            ):
                raise ReviewError("BILL_REVIEW_CAPACITY")
            now = await self._db._clock(session)
            if case is None:
                case = Case(
                    tenant_id=who.tenant_id,
                    id=uuid4(),
                    reconciliation_id=report_id,
                    ordinal=ordinal,
                    state=after,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
                session.add(case)
            else:
                case.state, case.version, case.updated_at = after, version + 1, now
            await session.flush()
            event = Event(
                tenant_id=who.tenant_id,
                case_id=case.id,
                version=case.version,
                customer_id=who.customer_id,
                actor_subject=who.subject,
                client_request_id=input.client_request_id,
                request_fingerprint=fingerprint,
                trace_id=trace_id,
                action=input.action,
                before_state=before,
                after_state=after,
                note=input.note,
                created_at=now,
            )
            session.add(event)
            await session.flush()
            return await self._receipt(session, who, event, replayed=False)

    async def queue(
        self, who: PurchaseScope, state: ReviewFilter = "attention", cursor: str | None = None
    ) -> ReviewQueue:
        if state not in ("attention", "recorded", "all"):
            raise ReviewError("BILL_REVIEW_INVALID")
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            query = (
                select(ReconciliationRow, ReconciliationEntryRow, Case)
                .join(
                    ReconciliationEntryRow,
                    and_(
                        ReconciliationEntryRow.tenant_id == ReconciliationRow.tenant_id,
                        ReconciliationEntryRow.reconciliation_id == ReconciliationRow.id,
                    ),
                )
                .outerjoin(
                    Case,
                    and_(
                        Case.tenant_id == ReconciliationEntryRow.tenant_id,
                        Case.reconciliation_id == ReconciliationEntryRow.reconciliation_id,
                        Case.ordinal == ReconciliationEntryRow.ordinal,
                    ),
                )
                .where(
                    ReconciliationRow.tenant_id == who.tenant_id,
                    ReconciliationRow.state == "succeeded",
                    ReconciliationEntryRow.issue != "matched",
                )
            )
            if state == "attention":
                query = query.where(or_(Case.id.is_(None), Case.state == "in_progress"))
            elif state == "recorded":
                query = query.where(Case.state == "recorded")
            if cursor is not None:
                try:
                    if len(cursor) > 43:
                        raise ValueError
                    report_text, ordinal_text = cursor.split(":")
                    report_id, ordinal = UUID(report_text), int(ordinal_text)
                    if str(report_id) != report_text or str(ordinal) != ordinal_text:
                        raise ValueError
                except (ValueError, AttributeError):
                    raise ReviewError("BILL_REVIEW_INVALID") from None
                previous, _ = await self._entry(session, who, report_id, ordinal)
                query = query.where(
                    or_(
                        ReconciliationRow.created_at < previous.created_at,
                        and_(
                            ReconciliationRow.created_at == previous.created_at,
                            ReconciliationRow.id < report_id,
                        ),
                        and_(
                            ReconciliationRow.created_at == previous.created_at,
                            ReconciliationRow.id == report_id,
                            ReconciliationEntryRow.ordinal > ordinal,
                        ),
                    )
                )
            rows = list(
                await session.execute(
                    query.order_by(
                        ReconciliationRow.created_at.desc(),
                        ReconciliationRow.id.desc(),
                        ReconciliationEntryRow.ordinal,
                    ).limit(21)
                )
            )
            items = tuple(_item(report, entry, case) for report, entry, case in rows[:20])
            return ReviewQueue(
                items=items,
                has_more=len(rows) > 20,
                next_cursor=f"{items[-1].reconciliation_id}:{items[-1].entry.ordinal}"
                if len(rows) > 20
                else None,
            )
