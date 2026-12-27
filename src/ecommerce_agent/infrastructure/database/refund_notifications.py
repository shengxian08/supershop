"""Authenticated refund inbox with durable deduplication and query leases."""

import re
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import (
    RefundError,
    RefundFailure,
    RefundSnapshot,
    RefundWork,
)
from ecommerce_agent.commerce.purchasing import PurchaseScope
from ecommerce_agent.commerce.refund_notifications import RefundNotification, RefundNotificationWork
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import _safe
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from ecommerce_agent.infrastructure.database.refund_notification_models import RefundNotificationRow

type BusinessRows = tuple[CheckoutRow, PaymentRow, AfterSaleRow, RefundRow]


def _reject() -> None:
    raise RefundError("REFUND_VERIFICATION_FAILED")


class PostgresRefundNotificationRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._aftersales = PostgresAfterSaleRepository(factory)
        self._db = self._aftersales._db

    async def _locks(
        self, session: AsyncSession, tenant: UUID, refund_id: UUID, *, skip: bool = False
    ) -> BusinessRows | None:
        identity = (
            await session.execute(
                select(RefundRow.order_id, RefundRow.payment_id, RefundRow.case_id).where(
                    RefundRow.tenant_id == tenant,
                    RefundRow.id == refund_id,
                )
            )
        ).one_or_none()
        if identity is None:
            return None
        order_id, payment_id, case_id = identity
        checkout = await session.get(
            CheckoutRow, (tenant, order_id), with_for_update={"skip_locked": skip}
        )
        if checkout is None:
            return None
        payment = await session.get(
            PaymentRow, (tenant, payment_id), with_for_update={"skip_locked": skip}
        )
        case = await session.get(
            AfterSaleRow, (tenant, case_id), with_for_update={"skip_locked": skip}
        )
        refund = await session.get(
            RefundRow, (tenant, refund_id), with_for_update={"skip_locked": skip}
        )
        if payment is None or case is None or refund is None:
            return None
        return checkout, payment, case, refund

    @_safe
    async def notify(self, provider_key: str, event: RefundNotification) -> None:
        if (
            not re.fullmatch(r"[0-9a-f]{64}", event.digest)
            or not re.fullmatch(r"[0-9a-f]{32}", event.refund_no)
            or not re.fullmatch(r"[!-~]{1,128}", event.event_id)
            or not re.fullmatch(r"[!-~]{1,80}", event.channel_refund_id)
            or event.state not in ("succeeded", "closed", "abnormal")
            or type(event.total_minor) is not int
            or type(event.refund_minor) is not int
        ):
            _reject()
        async with self._db._transaction() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"refund-event:{provider_key}:{event.event_id}"},
            )
            old = await session.scalar(
                select(RefundNotificationRow).where(
                    RefundNotificationRow.provider_key == provider_key,
                    RefundNotificationRow.event_id == event.event_id,
                )
            )
            if old is not None:
                if old.digest != event.digest:
                    _reject()
                return
            tenant = await session.scalar(
                select(RefundRow.tenant_id).where(
                    RefundRow.id == UUID(hex=event.refund_no),
                    RefundRow.provider_key == provider_key,
                )
            )
            if tenant is None:
                _reject()
                return
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"refund-inbox:{tenant}"},
            )
            rows = await self._locks(session, tenant, UUID(hex=event.refund_no))
            if rows is None:
                _reject()
                return
            checkout, payment, case, refund = rows
            command = self._aftersales._command(refund)
            if (
                refund.provider_key != provider_key
                or payment.provider_key != provider_key
                or refund.submitted_at is None
                or event.trade_no != command.trade_no
                or event.transaction_id != command.transaction_id
                or event.total_minor != command.total_minor
                or event.refund_minor != command.refund_minor
                or (event.currency is not None and event.currency != command.currency)
                or (
                    refund.channel_refund_id is not None
                    and event.channel_refund_id != refund.channel_refund_id
                )
                or refund.payment_id != case.payment_id
                or refund.order_id != case.order_id
                or case.amount_minor != command.refund_minor
                or case.currency != command.currency
                or case.customer_id != checkout.customer_id
                or case.actor_subject != checkout.actor_subject
                or payment.customer_id != checkout.customer_id
                or payment.actor_subject != checkout.actor_subject
                or payment.state != "paid"
                or payment.transaction_id != command.transaction_id
                or payment.amount_minor != command.total_minor
                or payment.currency != command.currency
            ):
                _reject()
            total, count = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(RefundNotificationRow.refund_id == refund.id),
                    ).where(RefundNotificationRow.tenant_id == tenant)
                )
            ).one()
            if total >= 100000 or count >= 100:
                raise RefundError("REFUND_UNAVAILABLE")
            now = await self._db._clock(session)
            session.add(
                RefundNotificationRow(
                    tenant_id=tenant,
                    id=uuid4(),
                    refund_id=refund.id,
                    provider_key=provider_key,
                    event_id=event.event_id,
                    digest=event.digest,
                    hint=event.state,
                    channel_refund_id=event.channel_refund_id,
                    state="pending",
                    attempts=0,
                    next_attempt_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()

    @_safe
    async def claim(self, provider_key: str) -> RefundNotificationWork | None:
        async with self._db._transaction() as session:
            now = await self._db._clock(session)
            candidates = (
                await session.execute(
                    select(
                        RefundNotificationRow.tenant_id,
                        RefundNotificationRow.id,
                        RefundNotificationRow.refund_id,
                    )
                    .where(
                        RefundNotificationRow.provider_key == provider_key,
                        RefundNotificationRow.state == "pending",
                        RefundNotificationRow.next_attempt_at <= now,
                        (
                            RefundNotificationRow.lease_until.is_(None)
                            | (RefundNotificationRow.lease_until <= now)
                        ),
                    )
                    .order_by(RefundNotificationRow.next_attempt_at, RefundNotificationRow.id)
                    .limit(20)
                )
            ).all()
            for tenant, notification_id, refund_id in candidates:
                rows = await self._locks(session, tenant, refund_id, skip=True)
                if rows is None:
                    continue
                row = await session.get(
                    RefundNotificationRow,
                    (tenant, notification_id),
                    with_for_update={"skip_locked": True},
                )
                now = await self._db._clock(session)
                if (
                    row is None
                    or row.state != "pending"
                    or row.next_attempt_at > now
                    or (row.lease_until is not None and row.lease_until > now)
                ):
                    continue
                refund = rows[3]
                if (
                    row.attempts >= 3
                    or refund.submitted_at is None
                    or refund.provider_key != provider_key
                ):
                    row.state, row.failure_code = "failed", "REFUND_REVIEW_REQUIRED"
                    row.lease = row.lease_until = None
                    row.updated_at = now
                    continue
                lease = uuid4()
                row.lease, row.lease_until = lease, now + timedelta(seconds=45)
                row.attempts += 1
                row.updated_at = now
                await session.flush()
                return RefundNotificationWork(
                    notification_id,
                    provider_key,
                    RefundWork(
                        self._aftersales._command(refund),
                        tenant,
                        refund.order_id,
                        refund.case_id,
                        lease,
                        True,
                        PurchaseScope(tenant, refund.approver_customer_id, refund.approver_subject),
                    ),
                )
            return None

    async def _current(
        self,
        session: AsyncSession,
        work: RefundNotificationWork,
    ) -> tuple[BusinessRows, RefundNotificationRow] | None:
        original = work.refund
        rows = await self._locks(session, original.tenant_id, original.command.refund_id)
        if rows is None:
            return None
        row = await session.get(
            RefundNotificationRow,
            (original.tenant_id, work.notification_id),
            with_for_update=True,
        )
        now = await self._db._clock(session)
        refund = rows[3]
        if (
            row is None
            or row.state != "pending"
            or row.lease != original.lease
            or row.lease_until is None
            or row.lease_until <= now
            or row.refund_id != refund.id
            or row.provider_key != work.provider_key
            or refund.provider_key != work.provider_key
            or refund.submitted_at is None
            or self._aftersales._command(refund) != original.command
            or refund.case_id != original.case_id
            or refund.order_id != original.order_id
            or original.actor.tenant_id != original.tenant_id
            or original.actor.customer_id != refund.approver_customer_id
            or original.actor.subject != refund.approver_subject
            or not original.submitted
        ):
            return None
        return rows, row

    def _retry(self, row: RefundNotificationRow, code: RefundFailure) -> None:
        row.failure_code = code
        row.state = "failed" if row.attempts >= 3 else "pending"
        row.lease = row.lease_until = None
        row.next_attempt_at = row.updated_at + timedelta(seconds=60)

    @_safe
    async def apply(self, work: RefundNotificationWork, snapshot: RefundSnapshot) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            rows, row = current
            checkout, payment, case, refund = rows
            if refund.state != "succeeded":
                order = await self._aftersales._bound(
                    session,
                    checkout,
                    payment,
                    case,
                    refund,
                    allow_review=True,
                )
                if order is None:
                    raise RefundError("REFUND_VERIFICATION_FAILED")
                now = await self._db._clock(session)
                if row.lease_until is None or row.lease_until <= now:
                    raise RefundError("REFUND_UNAVAILABLE")
                if snapshot.state == "missing":
                    if (
                        snapshot.refund_no != work.refund.command.refund_no
                        or snapshot.trade_no != work.refund.command.trade_no
                    ):
                        raise RefundError("REFUND_VERIFICATION_FAILED")
                    row.updated_at = now
                    self._retry(row, "REFUND_UNAVAILABLE")
                    return
                if snapshot.channel_refund_id != row.channel_refund_id:
                    raise RefundError("REFUND_VERIFICATION_FAILED")
                # All business changes and the inbox ACK commit together.
                await self._aftersales._apply_result(
                    session,
                    checkout,
                    payment,
                    case,
                    refund,
                    work.refund.actor,
                    snapshot,
                    allow_review=True,
                )
            row.updated_at = await self._db._clock(session)
            if row.lease_until is None or row.lease_until <= row.updated_at:
                # Roll back business changes made after an expired lease.
                raise RefundError("REFUND_UNAVAILABLE")
            if snapshot.state == "processing" and refund.state != "succeeded":
                self._retry(row, "REFUND_UNAVAILABLE")
                await session.flush()
                return
            row.state, row.failure_code = "done", None
            row.lease = row.lease_until = None
            await session.flush()

    @_safe
    async def fail(self, work: RefundNotificationWork, code: RefundFailure) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            row = current[1]
            row.updated_at = await self._db._clock(session)
            if row.lease_until is None or row.lease_until <= row.updated_at:
                return
            self._retry(row, code)
            await session.flush()
