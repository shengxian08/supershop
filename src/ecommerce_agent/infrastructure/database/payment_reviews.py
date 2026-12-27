"""Lease-bound merchant queries reuse payment settlement without channel I/O in SQL."""

from datetime import timedelta
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleProduct
from ecommerce_agent.commerce.payment_reviews import (
    ManagedPayment,
    ManagedPaymentDetail,
    ManagedPaymentPage,
    PaymentRecheck,
    PaymentReviewWork,
    SubmitPaymentRecheck,
)
from ecommerce_agent.commerce.payments import (
    PaymentCommand,
    PaymentError,
    PaymentFailure,
    PaymentState,
    PaymentWork,
    ProviderSnapshot,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseLine, PurchaseScope
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.payment_review_models import PaymentRecheckRow
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.purchasing import _digest, _safe
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow

_ACTIVE = ("queued", "running")


def _view(row: PaymentRecheckRow) -> PaymentRecheck:
    return PaymentRecheck.model_validate(
        dict(
            operation_id=row.id,
            client_request_id=row.client_request_id,
            payment_id=row.payment_id,
            reason=row.reason,
            status=row.status,
            outcome=row.outcome,
            payment_state=row.payment_state,
            observed_state=row.observed_state,
            failure_code=row.failure_code,
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )
    )


def _fingerprint(row: PaymentRow) -> str:
    # Leases and attempts belong to workers; all original business fields remain bound.
    return _digest(
        {
            "id": str(row.id),
            "tenant": str(row.tenant_id),
            "order": str(row.order_id),
            "customer": str(row.customer_id),
            "subject": row.actor_subject,
            "provider": row.provider_key,
            "amount": row.amount_minor,
            "currency": row.currency,
            "state": row.state,
            "transaction": row.transaction_id,
            "cancel_requested": row.cancel_requested,
            "cancel_reason": row.cancel_reason,
            "submitted_at": row.submitted_at.isoformat() if row.submitted_at else None,
            "updated_at": row.updated_at.isoformat(),
            "expires_at": row.expires_at.isoformat(),
        }
    )


class PostgresPaymentReviewRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._payments = PostgresPaymentRepository(factory)
        self._db = self._payments._db

    async def _products(
        self,
        session: AsyncSession,
        tenant: UUID,
        checkouts: tuple[CheckoutRow, ...],
    ) -> dict[UUID, tuple[AfterSaleProduct, ...]]:
        lines = {
            row.order_id: tuple(PurchaseLine.model_validate(item) for item in row.items)
            for row in checkouts
        }
        images = await self._db._line_images(
            session,
            tenant,
            (line.product_id for items in lines.values() for line in items),
        )
        return {
            order_id: tuple(
                AfterSaleProduct(
                    product_id=line.product_id,
                    sku=line.sku,
                    name=line.name,
                    quantity=line.quantity,
                    images=images.get(line.product_id, ()),
                )
                for line in items
            )
            for order_id, items in lines.items()
        }

    async def _managed(
        self,
        session: AsyncSession,
        payment: PaymentRow,
        order: OrderRow,
        checkout: CheckoutRow,
        provider_key: str | None,
        products: tuple[AfterSaleProduct, ...],
    ) -> ManagedPayment:
        active, latest = (
            await session.execute(
                select(
                    func.count().filter(PaymentRecheckRow.status.in_(_ACTIVE)),
                    func.max(PaymentRecheckRow.created_at),
                ).where(
                    PaymentRecheckRow.tenant_id == payment.tenant_id,
                    PaymentRecheckRow.payment_id == payment.id,
                )
            )
        ).one()
        return ManagedPayment.model_validate(
            dict(
                payment_id=payment.id,
                order_id=payment.order_id,
                order_no=order.order_no,
                state=payment.state,
                order_status=order.status,
                amount_minor=payment.amount_minor,
                currency=payment.currency,
                reservation_status=checkout.reservation_status,
                transaction_id=payment.transaction_id,
                created_at=payment.created_at,
                expires_at=payment.expires_at,
                updated_at=payment.updated_at,
                failure_code=payment.failure_code,
                submitted=payment.submitted_at is not None,
                cancel_requested=payment.cancel_requested,
                provider_matches=payment.provider_key == provider_key,
                recheck_pending=bool(active),
                next_recheck_at=latest + timedelta(seconds=30) if latest else None,
                products=products,
            )
        )

    @_safe
    async def list(
        self,
        who: PurchaseScope,
        provider_key: str | None,
        state: PaymentState | None = "review",
        cursor: UUID | None = None,
    ) -> ManagedPaymentPage:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            query = (
                select(PaymentRow, OrderRow, CheckoutRow)
                .join(
                    OrderRow,
                    (OrderRow.tenant_id == PaymentRow.tenant_id)
                    & (OrderRow.id == PaymentRow.order_id),
                )
                .join(
                    CheckoutRow,
                    (CheckoutRow.tenant_id == PaymentRow.tenant_id)
                    & (CheckoutRow.order_id == PaymentRow.order_id),
                )
                .where(PaymentRow.tenant_id == who.tenant_id)
            )
            if state is not None:
                query = query.where(PaymentRow.state == state)
            if cursor is not None:
                query = query.where(PaymentRow.id < cursor)
            rows = (await session.execute(query.order_by(PaymentRow.id.desc()).limit(21))).all()
            products = await self._products(
                session, who.tenant_id, tuple(row[2] for row in rows[:20])
            )
            items = tuple(
                [
                    await self._managed(
                        session, payment, order, checkout, provider_key, products[order.id]
                    )
                    for payment, order, checkout in rows[:20]
                ]
            )
            return ManagedPaymentPage(
                items=items,
                has_more=len(rows) > 20,
                next_cursor=str(items[-1].payment_id) if len(rows) > 20 else None,
            )

    async def _identity(self, session: AsyncSession, tenant: UUID, payment_id: UUID) -> UUID:
        order_id = await session.scalar(
            select(PaymentRow.order_id).where(
                PaymentRow.tenant_id == tenant, PaymentRow.id == payment_id
            )
        )
        if order_id is None:
            raise PaymentError("PAYMENT_NOT_FOUND")
        return order_id

    async def _locked_payment(
        self, session: AsyncSession, tenant: UUID, order_id: UUID, payment_id: UUID
    ) -> tuple[CheckoutRow, PaymentRow]:
        checkout = await session.get(CheckoutRow, (tenant, order_id), with_for_update=True)
        payment = await self._payments._payment(session, tenant, order_id)
        if checkout is None or payment is None or payment.id != payment_id:
            raise PaymentError("PAYMENT_NOT_FOUND")
        return checkout, payment

    @_safe
    async def get(
        self, who: PurchaseScope, payment_id: UUID, provider_key: str | None
    ) -> ManagedPaymentDetail:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            order_id = await self._identity(session, who.tenant_id, payment_id)
            checkout, payment = await self._locked_payment(
                session, who.tenant_id, order_id, payment_id
            )
            order = await session.get(OrderRow, (who.tenant_id, order_id))
            if order is None:
                raise PaymentError("PAYMENT_STORAGE_UNAVAILABLE")
            rows = (
                await session.scalars(
                    select(PaymentRecheckRow)
                    .where(
                        PaymentRecheckRow.tenant_id == who.tenant_id,
                        PaymentRecheckRow.payment_id == payment_id,
                    )
                    .order_by(PaymentRecheckRow.created_at.desc(), PaymentRecheckRow.id.desc())
                    .limit(20)
                )
            ).all()
            products = await self._products(session, who.tenant_id, (checkout,))
            return ManagedPaymentDetail(
                payment=await self._managed(
                    session, payment, order, checkout, provider_key, products[order.id]
                ),
                rechecks=tuple(_view(row) for row in rows),
            )

    @_safe
    async def submit(
        self,
        who: PurchaseScope,
        payment_id: UUID,
        input: SubmitPaymentRecheck,
        trace_id: UUID,
        provider_key: str | None,
    ) -> PaymentRecheck:
        input = SubmitPaymentRecheck.model_validate(input.model_dump())
        fingerprint = _digest([str(payment_id), input.reason])
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            # Serializes bounded admission and request identity before any business row locks.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"payment-rechecks:{who.tenant_id}"},
            )
            old = await session.scalar(
                select(PaymentRecheckRow).where(
                    PaymentRecheckRow.tenant_id == who.tenant_id,
                    PaymentRecheckRow.customer_id == who.customer_id,
                    PaymentRecheckRow.actor_subject == who.subject,
                    PaymentRecheckRow.client_request_id == input.client_request_id,
                )
            )
            if old is not None:
                if old.request_fingerprint != fingerprint:
                    raise PaymentError("PAYMENT_CONFLICT")
                return _view(old)
            order_id = await self._identity(session, who.tenant_id, payment_id)
            _, payment = await self._locked_payment(session, who.tenant_id, order_id, payment_id)
            if provider_key is None:
                raise PaymentError("PAYMENT_UNAVAILABLE")
            if payment.provider_key != provider_key or payment.state != "review":
                raise PaymentError("PAYMENT_REVIEW_REQUIRED")
            total = await session.scalar(
                select(func.count())
                .select_from(PaymentRecheckRow)
                .where(PaymentRecheckRow.tenant_id == who.tenant_id)
            )
            count, active, latest = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(PaymentRecheckRow.status.in_(_ACTIVE)),
                        func.max(PaymentRecheckRow.created_at),
                    ).where(
                        PaymentRecheckRow.tenant_id == who.tenant_id,
                        PaymentRecheckRow.payment_id == payment_id,
                    )
                )
            ).one()
            if (total or 0) >= 10000 or count >= 100:
                raise PurchaseError("PURCHASE_CAPACITY")
            now = await self._db._clock(session)
            if active or (latest is not None and latest + timedelta(seconds=30) > now):
                raise PaymentError("PAYMENT_CONFLICT")
            row = PaymentRecheckRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                payment_id=payment_id,
                customer_id=who.customer_id,
                actor_subject=who.subject,
                client_request_id=input.client_request_id,
                trace_id=trace_id,
                provider_key=provider_key,
                reason=input.reason,
                request_fingerprint=fingerprint,
                payment_fingerprint=_fingerprint(payment),
                status="queued",
                attempts=0,
                created_at=now,
            )
            session.add(row)
            await session.flush()
            return _view(row)

    @_safe
    async def recheck(
        self, who: PurchaseScope, payment_id: UUID, request_id: UUID
    ) -> PaymentRecheck:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            row = await session.scalar(
                select(PaymentRecheckRow).where(
                    PaymentRecheckRow.tenant_id == who.tenant_id,
                    PaymentRecheckRow.payment_id == payment_id,
                    PaymentRecheckRow.customer_id == who.customer_id,
                    PaymentRecheckRow.actor_subject == who.subject,
                    PaymentRecheckRow.client_request_id == request_id,
                )
            )
            if row is None:
                raise PaymentError("PAYMENT_NOT_FOUND")
            return _view(row)

    async def _authorized(self, session: AsyncSession, who: PurchaseScope) -> bool:
        try:
            await self._db._merchant(session, who, manager=True)
        except PurchaseError as error:
            if error.code != "PURCHASE_FORBIDDEN":
                raise
            return False
        return True

    async def _finish(
        self,
        session: AsyncSession,
        payment: PaymentRow,
        operation: PaymentRecheckRow,
        outcome: str,
        observed: str | None = None,
        code: PaymentFailure | None = None,
    ) -> None:
        if operation.lease is not None and payment.lease == operation.lease:
            payment.lease = payment.lease_until = None
        operation.status = (
            "failed"
            if outcome == "failed"
            else "cancelled"
            if outcome == "cancelled"
            else "succeeded"
        )
        operation.outcome, operation.payment_state = outcome, payment.state
        operation.observed_state, operation.failure_code = observed, code
        operation.finished_at = await self._db._clock(session)
        operation.lease = operation.lease_until = None
        await session.flush()

    @_safe
    async def claim(self, provider_key: str) -> PaymentReviewWork | None:
        async with self._db._transaction() as session:
            now = await self._db._clock(session)
            # Discover identities without locking operation/payment rows in reverse order.
            candidates = (
                await session.execute(
                    select(
                        PaymentRecheckRow.tenant_id,
                        PaymentRecheckRow.id,
                        PaymentRecheckRow.customer_id,
                        PaymentRecheckRow.actor_subject,
                        PaymentRecheckRow.payment_id,
                        PaymentRow.order_id,
                    )
                    .join(
                        PaymentRow,
                        (PaymentRow.tenant_id == PaymentRecheckRow.tenant_id)
                        & (PaymentRow.id == PaymentRecheckRow.payment_id),
                    )
                    .where(
                        PaymentRecheckRow.provider_key == provider_key,
                        PaymentRecheckRow.status.in_(_ACTIVE),
                        (
                            PaymentRecheckRow.lease_until.is_(None)
                            | (PaymentRecheckRow.lease_until <= now)
                        ),
                    )
                    .order_by(PaymentRecheckRow.created_at, PaymentRecheckRow.id)
                    .limit(20)
                )
            ).all()
            for tenant, operation_id, customer, subject, payment_id, order_id in candidates:
                who = PurchaseScope(tenant, customer, subject)
                authorized = await self._authorized(session, who)
                checkout = await session.get(
                    CheckoutRow, (tenant, order_id), with_for_update={"skip_locked": True}
                )
                if checkout is None:
                    continue
                payment = await session.get(
                    PaymentRow, (tenant, payment_id), with_for_update={"skip_locked": True}
                )
                if payment is None:
                    continue
                operation = await session.get(
                    PaymentRecheckRow, (tenant, operation_id), with_for_update={"skip_locked": True}
                )
                now = await self._db._clock(session)
                if (
                    operation is None
                    or operation.status not in _ACTIVE
                    or (operation.lease_until is not None and operation.lease_until > now)
                ):
                    continue
                if not authorized:
                    await self._finish(session, payment, operation, "cancelled")
                    continue
                if (
                    payment.state != "review"
                    or _fingerprint(payment) != operation.payment_fingerprint
                ):
                    await self._finish(session, payment, operation, "superseded")
                    continue
                if payment.lease_until is not None and payment.lease_until > now:
                    continue
                if operation.attempts >= 3:
                    await self._finish(
                        session, payment, operation, "failed", code="PAYMENT_UNAVAILABLE"
                    )
                    continue
                lease = uuid4()
                payment.lease = operation.lease = lease
                payment.lease_until = operation.lease_until = now + timedelta(seconds=45)
                operation.status, operation.started_at = "running", operation.started_at or now
                operation.attempts += 1
                await session.flush()
                return PaymentReviewWork(
                    PaymentWork(
                        PaymentCommand(
                            payment.id,
                            payment.amount_minor,
                            payment.currency,
                            payment.description,
                            payment.expires_at,
                        ),
                        payment.tenant_id,
                        payment.order_id,
                        lease,
                        payment.cancel_requested,
                        payment.submitted_at is not None,
                        payment.code_url is not None,
                    ),
                    operation.id,
                    who,
                )
            return None

    async def _current(
        self, session: AsyncSession, work: PaymentReviewWork
    ) -> tuple[CheckoutRow, PaymentRow, PaymentRecheckRow] | None:
        authorized = await self._authorized(session, work.actor)
        checkout, payment = await self._locked_payment(
            session, work.payment.tenant_id, work.payment.order_id, work.payment.command.payment_id
        )
        operation = await session.get(
            PaymentRecheckRow, (work.payment.tenant_id, work.operation_id), with_for_update=True
        )
        now = await self._db._clock(session)
        if (
            operation is None
            or operation.status != "running"
            or operation.lease != work.payment.lease
            or operation.lease_until is None
            or operation.lease_until <= now
            or operation.payment_id != payment.id
            or operation.customer_id != work.actor.customer_id
            or operation.actor_subject != work.actor.subject
            or operation.tenant_id != work.actor.tenant_id
        ):
            return None
        if not authorized:
            await self._finish(session, payment, operation, "cancelled")
            return None
        if (
            payment.lease != work.payment.lease
            or payment.state != "review"
            or _fingerprint(payment) != operation.payment_fingerprint
        ):
            await self._finish(session, payment, operation, "superseded")
            return None
        if payment.lease_until is None or payment.lease_until <= now:
            return None
        return checkout, payment, operation

    @_safe
    async def complete(self, work: PaymentReviewWork, snapshot: ProviderSnapshot) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            checkout, payment, operation = current
            order = await session.get(
                OrderRow, (payment.tenant_id, payment.order_id), with_for_update=True
            )
            if operation.lease_until is None or operation.lease_until <= await self._db._clock(
                session
            ):
                return
            consistent = (
                order is not None
                and order.total_amount_minor == payment.amount_minor
                and order.currency == payment.currency
                and order.customer_id == checkout.customer_id
                and checkout.customer_id == payment.customer_id
                and checkout.actor_subject == payment.actor_subject
            )
            consumable = (
                consistent
                and order is not None
                and order.status == "pending_payment"
                and checkout.reservation_status == "held"
            )
            releasable = consumable or (
                consistent
                and order is not None
                and order.status == "cancelled"
                and checkout.reservation_status == "released"
            )
            if (snapshot.state == "paid" and consumable) or (
                snapshot.state == "closed" and releasable
            ):
                await self._payments.apply_locked(session, checkout, payment, snapshot)
            else:
                payment.failure_code = "PAYMENT_REVIEW_REQUIRED"
                payment.updated_at = await self._db._clock(session)
            outcome = (
                "paid"
                if payment.state == "paid"
                else "closed"
                if payment.state == "expired"
                else "unresolved"
            )
            # Inventory lock waits in shared settlement must not commit an expired lease.
            if operation.lease_until <= await self._db._clock(session):
                raise PaymentError("PAYMENT_UNAVAILABLE")
            await self._finish(
                session,
                payment,
                operation,
                outcome,
                snapshot.state,
                cast(PaymentFailure | None, payment.failure_code),
            )

    @_safe
    async def fail(self, work: PaymentReviewWork, code: PaymentFailure) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            _, payment, operation = current
            payment.failure_code, payment.updated_at = code, await self._db._clock(session)
            await self._finish(session, payment, operation, "failed", code=code)
