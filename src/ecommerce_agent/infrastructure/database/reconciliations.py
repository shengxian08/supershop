"""Scoped durable bill jobs. Only immutable reports are written here, never funds."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, time, timedelta
from typing import cast
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.commerce.reconciliations import (
    SHANGHAI,
    EntryFilter,
    ReconciliationConfig,
    ReconciliationDetail,
    ReconciliationEntry,
    ReconciliationEntryPage,
    ReconciliationPage,
    ReconciliationSummary,
    ReconciliationWork,
    SubmitReconciliation,
    bill_window,
)
from ecommerce_agent.commerce.trade_bills import BillError, BillFailure, TradeBill
from ecommerce_agent.infrastructure.database.aftersales_models import RefundRow
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository, _digest
from ecommerce_agent.infrastructure.database.reconciliation_comparison import (
    LocalEvent,
    compare,
    parse_id,
)
from ecommerce_agent.infrastructure.database.reconciliation_models import (
    ReconciliationEntryRow,
    ReconciliationRow,
)

_ACTIVE = ("queued", "running")


def _summary(row: ReconciliationRow) -> ReconciliationSummary:
    stats: dict[str, object] = dict.fromkeys(
        (
            "total_count",
            "matched_count",
            "difference_count",
            "undated_local_count",
            "bill_payment_minor",
            "bill_refund_minor",
            "local_payment_minor",
            "local_refund_minor",
        ),
        0,
    )
    stats["outcome"] = None
    stats.update(row.summary or {})
    return ReconciliationSummary.model_validate(
        dict(
            reconciliation_id=row.id,
            bill_date=row.bill_date,
            state=row.state,
            failure_code=row.failure_code,
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
            **stats,
        )
    )


def _detail(row: ReconciliationRow) -> ReconciliationDetail:
    return ReconciliationDetail(
        report=_summary(row),
        client_request_id=row.client_request_id,
        reason=row.reason,
        snapshot_at=row.snapshot_at,
        sha256=row.sha256,
        channel_sha1=row.channel_sha1,
    )


class PostgresReconciliationRepository:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        *,
        tenant_id: UUID | None = None,
        provider_key: str | None = None,
        account_key: str | None = None,
    ) -> None:
        self._factory = factory
        self._db = PostgresPurchasingRepository(factory)
        self._tenant, self._provider, self._account = tenant_id, provider_key, account_key

    @asynccontextmanager
    async def _transaction(self, *, consistent: bool = False) -> AsyncIterator[AsyncSession]:
        try:
            async with self._factory.begin() as session:
                if consistent:
                    await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
                await session.execute(text("SET LOCAL lock_timeout = '3s'"))
                await session.execute(text("SET LOCAL statement_timeout = '15s'"))
                yield session
        except (SQLAlchemyError, ValidationError, OSError):
            raise BillError("BILL_STORAGE_UNAVAILABLE") from None

    def _enabled(self, tenant: UUID) -> bool:
        return bool(self._tenant == tenant and self._provider and self._account)

    def _configured(self, row: ReconciliationRow) -> bool:
        return (
            self._enabled(row.tenant_id)
            and row.provider_key == self._provider
            and row.account_key == self._account
        )

    async def _lock(self, session: AsyncSession, tenant: UUID) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": "trade-bill:" + str(tenant)},
        )

    async def config(self, who: PurchaseScope) -> ReconciliationConfig:
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            minimum, maximum = bill_window(await self._db._clock(session))
            return ReconciliationConfig(
                enabled=self._enabled(who.tenant_id), min_bill_date=minimum, max_bill_date=maximum
            )

    async def _request(
        self, session: AsyncSession, who: PurchaseScope, request_id: UUID
    ) -> ReconciliationRow | None:
        return cast(
            ReconciliationRow | None,
            await session.scalar(
                select(ReconciliationRow).where(
                    ReconciliationRow.tenant_id == who.tenant_id,
                    ReconciliationRow.customer_id == who.customer_id,
                    ReconciliationRow.actor_subject == who.subject,
                    ReconciliationRow.client_request_id == request_id,
                )
            ),
        )

    async def submit(
        self, who: PurchaseScope, input: SubmitReconciliation, trace_id: UUID
    ) -> ReconciliationDetail:
        fingerprint = _digest([input.bill_date.isoformat(), input.reason])
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            await self._lock(session, who.tenant_id)
            old = await self._request(session, who, input.client_request_id)
            if old is not None:
                if old.request_fingerprint != fingerprint:
                    raise BillError("BILL_CONFLICT")
                return _detail(old)
            if not self._enabled(who.tenant_id):
                raise BillError("BILL_UNAVAILABLE")
            now = await self._db._clock(session)
            minimum, maximum = bill_window(now)
            if not minimum <= input.bill_date <= maximum:
                raise BillError("BILL_INVALID")
            total, daily, active, latest = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(ReconciliationRow.bill_date == input.bill_date),
                        func.count().filter(ReconciliationRow.state.in_(_ACTIVE)),
                        func.max(ReconciliationRow.created_at).filter(
                            ReconciliationRow.bill_date == input.bill_date
                        ),
                    ).where(ReconciliationRow.tenant_id == who.tenant_id)
                )
            ).one()
            if active or (latest is not None and latest + timedelta(seconds=300) > now):
                raise BillError("BILL_CONFLICT")
            if total >= 1000 or daily >= 100:
                raise BillError("BILL_CAPACITY")
            row = ReconciliationRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                customer_id=who.customer_id,
                actor_subject=who.subject,
                client_request_id=input.client_request_id,
                trace_id=trace_id,
                provider_key=self._provider,
                account_key=self._account,
                request_fingerprint=fingerprint,
                reason=input.reason,
                bill_date=input.bill_date,
                state="queued",
                attempts=0,
                created_at=now,
            )
            session.add(row)
            await session.flush()
            return _detail(row)

    async def recover(self, who: PurchaseScope, request_id: UUID) -> ReconciliationDetail:
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            row = await self._request(session, who, request_id)
            if row is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            return _detail(row)

    async def _owned(
        self, session: AsyncSession, who: PurchaseScope, reconciliation_id: UUID
    ) -> ReconciliationRow:
        row = await session.get(ReconciliationRow, (who.tenant_id, reconciliation_id))
        if row is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        return row

    async def get(self, who: PurchaseScope, reconciliation_id: UUID) -> ReconciliationDetail:
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            return _detail(await self._owned(session, who, reconciliation_id))

    async def list(self, who: PurchaseScope, cursor: UUID | None = None) -> ReconciliationPage:
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            query = select(ReconciliationRow).where(ReconciliationRow.tenant_id == who.tenant_id)
            if cursor is not None:
                await self._owned(session, who, cursor)
                query = query.where(ReconciliationRow.id < cursor)
            rows = list(
                await session.scalars(query.order_by(ReconciliationRow.id.desc()).limit(21))
            )
            return ReconciliationPage(
                items=tuple(_summary(row) for row in rows[:20]),
                has_more=len(rows) > 20,
                next_cursor=rows[19].id if len(rows) > 20 else None,
            )

    async def entries(
        self,
        who: PurchaseScope,
        reconciliation_id: UUID,
        filter: EntryFilter = "differences",
        cursor: int | None = None,
    ) -> ReconciliationEntryPage:
        if filter not in ("differences", "all") or (cursor is not None and cursor < 1):
            raise BillError("BILL_INVALID")
        async with self._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            await self._owned(session, who, reconciliation_id)
            query = select(ReconciliationEntryRow).where(
                ReconciliationEntryRow.tenant_id == who.tenant_id,
                ReconciliationEntryRow.reconciliation_id == reconciliation_id,
            )
            if filter == "differences":
                query = query.where(ReconciliationEntryRow.issue != "matched")
            if cursor is not None:
                query = query.where(ReconciliationEntryRow.ordinal > cursor)
            rows = list(
                await session.scalars(query.order_by(ReconciliationEntryRow.ordinal).limit(21))
            )
            return ReconciliationEntryPage(
                items=tuple(ReconciliationEntry.model_validate(row.snapshot) for row in rows[:20]),
                has_more=len(rows) > 20,
                next_cursor=rows[19].ordinal if len(rows) > 20 else None,
            )

    async def _authorized(self, session: AsyncSession, who: PurchaseScope) -> bool:
        try:
            await self._db._merchant(session, who, manager=True)
            return True
        except PurchaseError:
            return False

    async def _finish(
        self,
        session: AsyncSession,
        row: ReconciliationRow,
        state: str,
        code: BillFailure | None = None,
    ) -> None:
        row.state, row.failure_code = state, code
        row.finished_at = await self._db._clock(session)
        row.lease = row.lease_until = None

    async def claim(self) -> ReconciliationWork | None:
        if self._tenant is None:
            return None
        async with self._transaction() as session:
            ids = list(
                await session.execute(
                    select(
                        ReconciliationRow.tenant_id,
                        ReconciliationRow.id,
                        ReconciliationRow.customer_id,
                        ReconciliationRow.actor_subject,
                    )
                    .where(
                        ReconciliationRow.tenant_id == self._tenant,
                        or_(
                            ReconciliationRow.state == "queued",
                            and_(
                                ReconciliationRow.state == "running",
                                ReconciliationRow.lease_until <= func.clock_timestamp(),
                            ),
                        ),
                    )
                    .order_by(ReconciliationRow.created_at, ReconciliationRow.id)
                    .limit(100)
                )
            )
            for tenant, row_id, customer, subject in ids:
                who = PurchaseScope(tenant, customer, subject)
                authorized = await self._authorized(session, who)
                row = await session.get(
                    ReconciliationRow, (tenant, row_id), with_for_update={"skip_locked": True}
                )
                if row is None or row.state not in _ACTIVE:
                    continue
                now = await self._db._clock(session)
                if row.lease_until is not None and row.lease_until > now:
                    continue
                if not authorized or not self._configured(row):
                    await self._finish(session, row, "cancelled", "BILL_SCOPE_CONFLICT")
                    continue
                if row.attempts >= 3:
                    await self._finish(session, row, "failed", "BILL_UNAVAILABLE")
                    continue
                row.state, row.lease = "running", uuid4()
                row.lease_until = now + timedelta(seconds=120)
                row.started_at = row.started_at or now
                row.attempts += 1
                return ReconciliationWork(
                    row.id,
                    who,
                    row.lease,
                    row.provider_key,
                    row.account_key,
                    row.bill_date,
                    row.request_fingerprint,
                )
            return None

    async def _current(
        self, session: AsyncSession, work: ReconciliationWork
    ) -> ReconciliationRow | None:
        authorized = await self._authorized(session, work.actor)
        row = await session.get(
            ReconciliationRow, (work.actor.tenant_id, work.reconciliation_id), with_for_update=True
        )
        if (
            row is None
            or row.state != "running"
            or row.lease != work.lease
            or row.customer_id != work.actor.customer_id
            or row.actor_subject != work.actor.subject
            or row.provider_key != work.provider_key
            or row.account_key != work.account_key
            or row.bill_date != work.bill_date
            or row.request_fingerprint != work.request_fingerprint
        ):
            return None
        now = await self._db._clock(session)
        if row.lease_until is None or row.lease_until <= now:
            return None
        if not authorized or not self._configured(row):
            await self._finish(session, row, "cancelled", "BILL_SCOPE_CONFLICT")
            return None
        return row

    async def fail(self, work: ReconciliationWork, code: BillFailure) -> None:
        async with self._transaction() as session:
            row = await self._current(session, work)
            if row is not None:
                await self._finish(session, row, "failed", code)

    async def complete(self, work: ReconciliationWork, bill: TradeBill) -> None:
        async with self._transaction(consistent=True) as session:
            row = await self._current(session, work)
            if row is None:
                return
            if bill.bill_date != row.bill_date or (bill.no_statement and bill.entries):
                raise BillError("BILL_VERIFICATION_FAILED")
            if len(bill.entries) > 20_000:
                raise BillError("BILL_TOO_LARGE")
            locals = await self._locals(session, row, bill)
            result = compare(bill, locals, row.provider_key, row.account_key)
            count = await session.scalar(
                select(func.count())
                .select_from(ReconciliationEntryRow)
                .where(ReconciliationEntryRow.tenant_id == row.tenant_id)
            )
            if cast(int, count) + len(result.entries) > 1_000_000:
                raise BillError("BILL_CAPACITY")
            now = await self._db._clock(session)
            if row.lease_until is None or row.lease_until <= now:
                return
            row.summary = {key: value for key, value in asdict(result).items() if key != "entries"}
            row.summary["total_count"] = len(result.entries)
            row.snapshot_at = now
            row.sha256, row.channel_sha1 = bill.sha256, bill.channel_sha1
            await self._finish(session, row, "succeeded")
            session.add_all(
                [
                    ReconciliationEntryRow(
                        tenant_id=row.tenant_id,
                        reconciliation_id=row.id,
                        ordinal=item.ordinal,
                        issue=item.issue,
                        snapshot=item.model_dump(mode="json"),
                    )
                    for item in result.entries
                ]
            )
            await session.flush()

    async def _locals(
        self, session: AsyncSession, row: ReconciliationRow, bill: TradeBill
    ) -> Sequence[LocalEvent]:
        payment_ids = {
            identity for entry in bill.entries if (identity := parse_id(entry.trade_no)) is not None
        }
        refund_ids = {
            identity
            for entry in bill.entries
            if (identity := parse_id(entry.refund_no)) is not None
        }
        # UUIDs are globally unique. Reject the entire bill before projecting any foreign fact.
        for model, ids in ((PaymentRow, payment_ids), (RefundRow, refund_ids)):
            foreign = await session.scalar(
                select(model.id).where(model.id.in_(ids), model.tenant_id != row.tenant_id).limit(1)
            )
            if foreign is not None:
                raise BillError("BILL_SCOPE_CONFLICT")
        start = datetime.combine(row.bill_date, time.min, SHANGHAI)
        end = start + timedelta(days=1)
        account = or_(
            PaymentRow.channel_account_key == row.account_key,
            and_(
                PaymentRow.channel_account_key.is_(None),
                PaymentRow.provider_key == row.provider_key,
            ),
        )
        payment_candidate = and_(
            account,
            PaymentRow.state == "paid",
            or_(
                PaymentRow.channel_paid_at.is_(None),
                and_(PaymentRow.channel_paid_at >= start, PaymentRow.channel_paid_at < end),
            ),
        )
        payment_rows = list(
            await session.execute(
                select(
                    PaymentRow,
                    OrderRow.order_no,
                    payment_candidate.label("candidate"),
                )
                .join(
                    OrderRow,
                    and_(
                        OrderRow.tenant_id == PaymentRow.tenant_id,
                        OrderRow.id == PaymentRow.order_id,
                    ),
                )
                .where(
                    PaymentRow.tenant_id == row.tenant_id,
                    or_(payment_candidate, PaymentRow.id.in_(payment_ids)),
                )
                .order_by(PaymentRow.id)
                .limit(20_001)
            )
        )
        refund_candidate = and_(
            account,
            or_(
                and_(RefundRow.channel_accepted_at >= start, RefundRow.channel_accepted_at < end),
                and_(RefundRow.channel_accepted_at.is_(None), RefundRow.submitted_at.is_not(None)),
            ),
        )
        refund_rows = list(
            await session.execute(
                select(
                    RefundRow,
                    PaymentRow.channel_account_key,
                    OrderRow.order_no,
                    refund_candidate.label("candidate"),
                )
                .join(
                    PaymentRow,
                    and_(
                        PaymentRow.tenant_id == RefundRow.tenant_id,
                        PaymentRow.id == RefundRow.payment_id,
                    ),
                )
                .join(
                    OrderRow,
                    and_(
                        OrderRow.tenant_id == RefundRow.tenant_id, OrderRow.id == RefundRow.order_id
                    ),
                )
                .where(
                    RefundRow.tenant_id == row.tenant_id,
                    or_(refund_candidate, RefundRow.id.in_(refund_ids)),
                )
                .order_by(RefundRow.id)
                .limit(20_001)
            )
        )
        if len(payment_rows) + len(refund_rows) > 20_000:
            raise BillError("BILL_TOO_LARGE")
        return [
            LocalEvent(
                "payment",
                p.id,
                None,
                p.order_id,
                order_no,
                p.amount_minor,
                p.state,
                p.channel_paid_at,
                p.transaction_id,
                None,
                p.provider_key,
                p.channel_account_key,
                bool(candidate),
            )
            for p, order_no, candidate in payment_rows
        ] + [
            LocalEvent(
                "refund",
                r.payment_id,
                r.id,
                r.order_id,
                order_no,
                r.refund_minor,
                r.state,
                r.channel_accepted_at,
                r.transaction_id,
                r.channel_refund_id,
                r.provider_key,
                account_key,
                bool(candidate),
            )
            for r, account_key, order_no, candidate in refund_rows
        ]
