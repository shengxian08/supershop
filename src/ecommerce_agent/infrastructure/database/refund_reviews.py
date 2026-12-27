"""Durable merchant query jobs with independent leases and atomic refund settlement."""

from collections.abc import Sequence
from dataclasses import asdict
from datetime import timedelta
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import (
    AfterSaleProduct,
    RefundError,
    RefundFailure,
    RefundSnapshot,
    RefundWork,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.commerce.refund_reviews import (
    ManagedRefund,
    ManagedRefundDetail,
    ManagedRefundPage,
    RefundNotificationView,
    RefundRecheck,
    RefundReviewWork,
    SubmitRefundRecheck,
)
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.purchasing import _digest, _safe
from ecommerce_agent.infrastructure.database.refund_notification_models import RefundNotificationRow
from ecommerce_agent.infrastructure.database.refund_notifications import (
    BusinessRows,
    PostgresRefundNotificationRepository,
)
from ecommerce_agent.infrastructure.database.refund_review_models import RefundRecheckRow

_ACTIVE = ("queued", "running")
type ReviewFilter = Literal["attention", "all", "queued", "processing", "succeeded", "review"]


def _view(row: RefundRecheckRow) -> RefundRecheck:
    return RefundRecheck.model_validate(
        {
            "operation_id": row.id,
            "client_request_id": row.client_request_id,
            "refund_id": row.refund_id,
            "reason": row.reason,
            "status": row.status,
            "outcome": row.outcome,
            "refund_state": row.refund_state,
            "observed_state": row.observed_state,
            "failure_code": row.failure_code,
            "created_at": row.created_at,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
        }
    )


def _notification(row: RefundNotificationRow) -> RefundNotificationView:
    return RefundNotificationView.model_validate(
        {
            "notification_id": row.id,
            "status": row.state,
            "hint": row.hint,
            "attempts": row.attempts,
            "failure_code": row.failure_code,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "next_attempt_at": row.next_attempt_at if row.state == "pending" else None,
        }
    )


def _fingerprint(rows: BusinessRows, order: OrderRow) -> str:
    # Bind business identity and state, excluding the independent workers' scheduling leases.
    checkout, payment, case, refund = rows
    fields = [
        (checkout, ("tenant_id", "order_id", "customer_id", "actor_subject", "reservation_status")),
        (
            payment,
            (
                "id",
                "order_id",
                "customer_id",
                "actor_subject",
                "provider_key",
                "state",
                "transaction_id",
                "amount_minor",
                "currency",
            ),
        ),
        (
            case,
            (
                "id",
                "order_id",
                "payment_id",
                "customer_id",
                "actor_subject",
                "status",
                "version",
                "amount_minor",
                "currency",
                "restocked",
            ),
        ),
        (
            refund,
            (
                "id",
                "tenant_id",
                "case_id",
                "order_id",
                "payment_id",
                "provider_key",
                "transaction_id",
                "total_minor",
                "refund_minor",
                "currency",
                "notify_url",
                "approver_customer_id",
                "approver_subject",
                "state",
                "channel_refund_id",
                "failure_code",
                "submitted_at",
                "updated_at",
            ),
        ),
        (order, ("id", "tenant_id", "customer_id", "status", "total_amount_minor", "currency")),
    ]
    return _digest([[str(getattr(row, field)) for field in names] for row, names in fields])


def _work_fingerprint(work: RefundWork) -> str:
    return _digest(
        [
            [str(value) for value in asdict(work.command).values()],
            str(work.tenant_id),
            str(work.order_id),
            str(work.case_id),
            work.submitted,
            str(work.actor.tenant_id),
            str(work.actor.customer_id),
            work.actor.subject,
        ]
    )


class PostgresRefundReviewRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._inbox = PostgresRefundNotificationRepository(factory)
        self._aftersales = self._inbox._aftersales
        self._db = self._aftersales._db

    def _query(self, tenant: UUID) -> tuple[Select[tuple[Any, ...]], ColumnElement[bool]]:
        checks = (
            select(
                RefundRecheckRow.refund_id.label("refund_id"),
                func.count().filter(RefundRecheckRow.status.in_(_ACTIVE)).label("active"),
                func.count().filter(RefundRecheckRow.status == "failed").label("failed"),
                func.max(RefundRecheckRow.created_at).label("latest"),
            )
            .where(RefundRecheckRow.tenant_id == tenant)
            .group_by(RefundRecheckRow.refund_id)
            .subquery()
        )
        notices = (
            select(
                RefundNotificationRow.refund_id.label("refund_id"),
                func.count().filter(RefundNotificationRow.state == "pending").label("pending"),
                func.count().filter(RefundNotificationRow.state == "failed").label("failed"),
                func.max(RefundNotificationRow.created_at).label("latest"),
            )
            .where(RefundNotificationRow.tenant_id == tenant)
            .group_by(RefundNotificationRow.refund_id)
            .subquery()
        )
        attention = (RefundRow.state != "succeeded") & (
            (RefundRow.state == "review")
            | RefundRow.failure_code.is_not(None)
            | (func.coalesce(notices.c.failed, 0) > 0)
            | (func.coalesce(checks.c.failed, 0) > 0)
        )
        query = (
            select(
                RefundRow,
                AfterSaleRow,
                OrderRow,
                func.coalesce(checks.c.active, 0),
                checks.c.latest,
                func.coalesce(notices.c.pending, 0),
                func.coalesce(notices.c.failed, 0),
                notices.c.latest,
                attention,
            )
            .join(
                AfterSaleRow,
                (AfterSaleRow.tenant_id == RefundRow.tenant_id)
                & (AfterSaleRow.id == RefundRow.case_id),
            )
            .join(
                OrderRow,
                (OrderRow.tenant_id == RefundRow.tenant_id) & (OrderRow.id == RefundRow.order_id),
            )
            .outerjoin(checks, checks.c.refund_id == RefundRow.id)
            .outerjoin(notices, notices.c.refund_id == RefundRow.id)
            .where(RefundRow.tenant_id == tenant)
        )
        return query, attention

    def _managed(
        self,
        data: Sequence[Any],
        provider_key: str | None,
        products: tuple[AfterSaleProduct, ...],
    ) -> ManagedRefund:
        refund, case, order, active, latest, pending, failed, notification_latest, attention = data
        return ManagedRefund.model_validate(
            dict(
                refund_id=refund.id,
                case_id=case.id,
                order_id=order.id,
                order_no=order.order_no,
                state=refund.state,
                case_status=case.status,
                order_status=order.status,
                amount_minor=refund.refund_minor,
                currency=refund.currency,
                submitted=refund.submitted_at is not None,
                provider_matches=refund.provider_key == provider_key,
                failure_code=refund.failure_code,
                created_at=refund.created_at,
                updated_at=refund.updated_at,
                recheck_pending=bool(active),
                next_recheck_at=latest + timedelta(seconds=30) if latest else None,
                notification_pending=pending,
                notification_failed=failed,
                last_notification_at=notification_latest,
                needs_attention=attention,
                products=products,
            )
        )

    @_safe
    async def list(
        self,
        who: PurchaseScope,
        provider_key: str | None,
        state: ReviewFilter = "attention",
        cursor: UUID | None = None,
    ) -> ManagedRefundPage:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            query, attention = self._query(who.tenant_id)
            if state == "attention":
                query = query.where(attention)
            elif state != "all":
                query = query.where(RefundRow.state == state)
            if cursor is not None:
                query = query.where(RefundRow.id < cursor)
            rows = (await session.execute(query.order_by(RefundRow.id.desc()).limit(21))).all()
            products = await self._aftersales._products(
                session, who.tenant_id, tuple(row[1] for row in rows[:20])
            )
            items = tuple(
                self._managed(row, provider_key, products[row[1].id]) for row in rows[:20]
            )
            return ManagedRefundPage(
                items=items,
                has_more=len(rows) > 20,
                next_cursor=str(items[-1].refund_id) if len(rows) > 20 else None,
            )

    async def _locks(self, session: AsyncSession, tenant: UUID, refund_id: UUID) -> BusinessRows:
        rows = await self._inbox._locks(session, tenant, refund_id)
        if rows is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        return rows

    async def _order(self, session: AsyncSession, rows: BusinessRows) -> OrderRow:
        refund = rows[3]
        order = await session.get(
            OrderRow, (refund.tenant_id, refund.order_id), with_for_update=True
        )
        if order is None:
            raise RefundError("REFUND_STORAGE_UNAVAILABLE")
        return order

    @_safe
    async def get_by_order_no(
        self, who: PurchaseScope, order_no: str, provider_key: str | None,
    ) -> ManagedRefundDetail:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            refund_id = await session.scalar(select(RefundRow.id).join(OrderRow, (
                OrderRow.tenant_id == RefundRow.tenant_id
            ) & (OrderRow.id == RefundRow.order_id)).where(
                RefundRow.tenant_id == who.tenant_id, OrderRow.order_no == order_no,
            ).order_by(RefundRow.created_at.desc(), RefundRow.id.desc()).limit(1))
            if refund_id is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
        # get() repeats authorization, so a revocation between these reads cannot expose a DTO.
        return await self.get(who, refund_id, provider_key)

    @_safe
    async def get(
        self, who: PurchaseScope, refund_id: UUID, provider_key: str | None
    ) -> ManagedRefundDetail:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            rows = await self._locks(session, who.tenant_id, refund_id)
            await self._order(session, rows)
            query, _ = self._query(who.tenant_id)
            managed = (await session.execute(query.where(RefundRow.id == refund_id))).one()
            products = await self._aftersales._products(session, who.tenant_id, (managed[1],))
            checks = (
                await session.scalars(
                    select(RefundRecheckRow)
                    .where(
                        RefundRecheckRow.tenant_id == who.tenant_id,
                        RefundRecheckRow.refund_id == refund_id,
                    )
                    .order_by(RefundRecheckRow.created_at.desc(), RefundRecheckRow.id.desc())
                    .limit(21)
                )
            ).all()
            notices = (
                await session.scalars(
                    select(RefundNotificationRow)
                    .where(
                        RefundNotificationRow.tenant_id == who.tenant_id,
                        RefundNotificationRow.refund_id == refund_id,
                    )
                    .order_by(
                        RefundNotificationRow.created_at.desc(), RefundNotificationRow.id.desc()
                    )
                    .limit(21)
                )
            ).all()
            return ManagedRefundDetail(
                refund=self._managed(managed, provider_key, products[managed[1].id]),
                rechecks=tuple(_view(row) for row in checks[:20]),
                rechecks_has_more=len(checks) > 20,
                notifications=tuple(_notification(row) for row in notices[:20]),
                notifications_has_more=len(notices) > 20,
            )

    @_safe
    async def submit(
        self,
        who: PurchaseScope,
        refund_id: UUID,
        input: SubmitRefundRecheck,
        trace_id: UUID,
        provider_key: str | None,
    ) -> RefundRecheck:
        input = SubmitRefundRecheck.model_validate(input.model_dump())
        fingerprint = _digest([str(refund_id), input.reason])
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"refund-rechecks:{who.tenant_id}"},
            )
            old = await session.scalar(
                select(RefundRecheckRow).where(
                    RefundRecheckRow.tenant_id == who.tenant_id,
                    RefundRecheckRow.customer_id == who.customer_id,
                    RefundRecheckRow.actor_subject == who.subject,
                    RefundRecheckRow.client_request_id == input.client_request_id,
                )
            )
            if old is not None:
                if old.request_fingerprint != fingerprint:
                    raise PurchaseError("PURCHASE_CONFLICT")
                return _view(old)
            rows = await self._locks(session, who.tenant_id, refund_id)
            refund = rows[3]
            order = await self._order(session, rows)
            if (
                provider_key is None
                or refund.provider_key != provider_key
                or refund.submitted_at is None
                or refund.state not in ("queued", "processing", "review")
            ):
                raise RefundError("REFUND_REVIEW_REQUIRED")
            if await self._aftersales._bound(session, *rows, allow_review=True) is None:
                raise RefundError("REFUND_REVIEW_REQUIRED")
            total, count, active, latest = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(RefundRecheckRow.refund_id == refund_id),
                        func.count().filter(
                            (RefundRecheckRow.refund_id == refund_id)
                            & RefundRecheckRow.status.in_(_ACTIVE)
                        ),
                        func.max(RefundRecheckRow.created_at).filter(
                            RefundRecheckRow.refund_id == refund_id
                        ),
                    ).where(RefundRecheckRow.tenant_id == who.tenant_id)
                )
            ).one()
            if total >= 10000 or count >= 100:
                raise PurchaseError("PURCHASE_CAPACITY")
            now = await self._db._clock(session)
            if active or (latest is not None and latest + timedelta(seconds=30) > now):
                raise PurchaseError("PURCHASE_CONFLICT")
            row = RefundRecheckRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                refund_id=refund_id,
                customer_id=who.customer_id,
                actor_subject=who.subject,
                client_request_id=input.client_request_id,
                trace_id=trace_id,
                provider_key=provider_key,
                reason=input.reason,
                request_fingerprint=fingerprint,
                refund_fingerprint=_fingerprint(rows, order),
                command_fingerprint=_work_fingerprint(
                    RefundWork(
                        self._aftersales._command(refund),
                        refund.tenant_id,
                        refund.order_id,
                        refund.case_id,
                        uuid4(),
                        True,
                        PurchaseScope(
                            refund.tenant_id, refund.approver_customer_id, refund.approver_subject
                        ),
                    )
                ),
                status="queued",
                attempts=0,
                created_at=now,
            )
            session.add(row)
            await session.flush()
            return _view(row)

    @_safe
    async def recheck(self, who: PurchaseScope, refund_id: UUID, request_id: UUID) -> RefundRecheck:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            row = await session.scalar(
                select(RefundRecheckRow).where(
                    RefundRecheckRow.tenant_id == who.tenant_id,
                    RefundRecheckRow.refund_id == refund_id,
                    RefundRecheckRow.customer_id == who.customer_id,
                    RefundRecheckRow.actor_subject == who.subject,
                    RefundRecheckRow.client_request_id == request_id,
                )
            )
            if row is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            return _view(row)

    async def _authorized(self, session: AsyncSession, who: PurchaseScope) -> bool:
        try:
            await self._db._merchant(session, who, manager=True)
        except PurchaseError as error:
            if error.code not in ("PURCHASE_FORBIDDEN", "PURCHASE_NOT_FOUND"):
                raise
            return False
        return True

    async def _finish(
        self,
        session: AsyncSession,
        refund: RefundRow,
        operation: RefundRecheckRow,
        outcome: str,
        observed: str | None = None,
        code: RefundFailure | None = None,
    ) -> None:
        operation.status = (
            "failed"
            if outcome == "failed"
            else "cancelled"
            if outcome == "cancelled"
            else "succeeded"
        )
        operation.outcome, operation.refund_state = outcome, refund.state
        operation.observed_state, operation.failure_code = observed, code
        operation.finished_at = await self._db._clock(session)
        operation.lease = operation.lease_until = None
        await session.flush()

    @_safe
    async def claim(self, provider_key: str) -> RefundReviewWork | None:
        async with self._db._transaction() as session:
            now = await self._db._clock(session)
            candidates = (
                await session.execute(
                    select(
                        RefundRecheckRow.tenant_id,
                        RefundRecheckRow.id,
                        RefundRecheckRow.customer_id,
                        RefundRecheckRow.actor_subject,
                        RefundRecheckRow.refund_id,
                    )
                    .where(
                        RefundRecheckRow.provider_key == provider_key,
                        RefundRecheckRow.status.in_(_ACTIVE),
                        RefundRecheckRow.lease_until.is_(None)
                        | (RefundRecheckRow.lease_until <= now),
                    )
                    .order_by(RefundRecheckRow.created_at, RefundRecheckRow.id)
                    .limit(20)
                )
            ).all()
            for tenant, operation_id, customer, subject, refund_id in candidates:
                who = PurchaseScope(tenant, customer, subject)
                authorized = await self._authorized(session, who)
                rows = await self._inbox._locks(session, tenant, refund_id, skip=True)
                if rows is None:
                    continue
                operation = await session.get(
                    RefundRecheckRow, (tenant, operation_id), with_for_update={"skip_locked": True}
                )
                if operation is None:
                    continue
                order = await self._order(session, rows)
                now = await self._db._clock(session)
                if operation.status not in _ACTIVE or (
                    operation.lease_until is not None and operation.lease_until > now
                ):
                    continue
                refund = rows[3]
                if not authorized:
                    await self._finish(session, refund, operation, "cancelled")
                    continue
                if (
                    refund.provider_key != provider_key
                    or _fingerprint(rows, order) != operation.refund_fingerprint
                ):
                    await self._finish(session, refund, operation, "superseded")
                    continue
                if operation.attempts >= 3:
                    await self._finish(
                        session, refund, operation, "failed", code="REFUND_UNAVAILABLE"
                    )
                    continue
                lease = uuid4()
                operation.lease, operation.lease_until = lease, now + timedelta(seconds=45)
                operation.status, operation.started_at = "running", operation.started_at or now
                operation.attempts += 1
                await session.flush()
                return RefundReviewWork(
                    RefundWork(
                        self._aftersales._command(refund),
                        tenant,
                        refund.order_id,
                        refund.case_id,
                        lease,
                        True,
                        PurchaseScope(tenant, refund.approver_customer_id, refund.approver_subject),
                    ),
                    operation.id,
                    who,
                    provider_key,
                )
            return None

    async def _current(
        self, session: AsyncSession, work: RefundReviewWork
    ) -> tuple[BusinessRows, RefundRecheckRow] | None:
        original = work.refund
        if original.tenant_id != work.actor.tenant_id:
            return None
        authorized = await self._authorized(session, work.actor)
        rows = await self._inbox._locks(session, original.tenant_id, original.command.refund_id)
        if rows is None:
            return None
        operation = await session.get(
            RefundRecheckRow, (original.tenant_id, work.operation_id), with_for_update=True
        )
        refund = rows[3]
        if (
            operation is None
            or operation.status != "running"
            or operation.lease != original.lease
            or operation.refund_id != refund.id
            or operation.customer_id != work.actor.customer_id
            or operation.actor_subject != work.actor.subject
            or operation.provider_key != work.provider_key
            or _work_fingerprint(original) != operation.command_fingerprint
        ):
            return None
        order = await self._order(session, rows)
        now = await self._db._clock(session)
        if operation.lease_until is None or operation.lease_until <= now:
            return None
        if not authorized:
            await self._finish(session, refund, operation, "cancelled")
            return None
        if (
            refund.provider_key != work.provider_key
            or _fingerprint(rows, order) != operation.refund_fingerprint
        ):
            await self._finish(session, refund, operation, "superseded")
            return None
        return rows, operation

    @_safe
    async def complete(self, work: RefundReviewWork, snapshot: RefundSnapshot) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            rows, operation = current
            refund = rows[3]
            command = work.refund.command
            if snapshot.state == "missing":
                if snapshot.refund_no != command.refund_no or snapshot.trade_no != command.trade_no:
                    raise RefundError("REFUND_VERIFICATION_FAILED")
            else:
                # The shared core may clear its automatic lease; this job never owns that lease.
                original_lease, original_until = refund.lease, refund.lease_until
                await self._aftersales._apply_result(
                    session, *rows, work.actor, snapshot, allow_review=True
                )
                refund.lease, refund.lease_until = original_lease, original_until
            if operation.lease_until is None or operation.lease_until <= await self._db._clock(
                session
            ):
                raise RefundError("REFUND_UNAVAILABLE")
            await self._finish(
                session,
                refund,
                operation,
                "refunded" if refund.state == "succeeded" else "unresolved",
                snapshot.state,
                cast(RefundFailure | None, refund.failure_code),
            )

    @_safe
    async def fail(self, work: RefundReviewWork, code: RefundFailure) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            await self._finish(session, current[0][3], current[1], "failed", code=code)
