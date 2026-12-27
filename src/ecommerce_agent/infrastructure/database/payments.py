"""Short payment transactions; provider calls are orchestrated outside this module."""

from collections.abc import Awaitable, Callable, Coroutine
from datetime import timedelta
from functools import wraps
from typing import Any, Literal, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.payments import (
    PaymentCommand,
    PaymentError,
    PaymentFailure,
    PaymentNotification,
    PaymentState,
    PaymentView,
    PaymentWork,
    ProviderSnapshot,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentEventRow, PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    InventoryRow,
    StockReservationRow,
)


def _safe[**P, T](operation: Callable[P, Awaitable[T]]) -> Callable[P, Coroutine[Any, Any, T]]:
    @wraps(operation)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await operation(*args, **kwargs)
        except PurchaseError as error:
            code: PaymentFailure = (
                "PAYMENT_STORAGE_UNAVAILABLE"
                if error.code == "PURCHASE_STORAGE_UNAVAILABLE"
                else "PAYMENT_NOT_FOUND"
            )
        except (SQLAlchemyError, ValidationError, OSError):
            code = "PAYMENT_STORAGE_UNAVAILABLE"
        raise PaymentError(code)

    return wrapped


def _view(row: PaymentRow) -> PaymentView:
    return PaymentView(
        payment_id=row.id,
        order_id=row.order_id,
        state=cast(PaymentState, row.state),
        amount_minor=row.amount_minor,
        code_url=row.code_url if row.state == "open" and not row.cancel_requested else None,
        cancel_requested=row.cancel_requested,
        expires_at=row.expires_at,
        updated_at=row.updated_at,
        failure_code=cast(PaymentFailure | None, row.failure_code),
    )


def _valid_code_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            len(value) <= 2048
            and not any(ord(c) < 33 for c in value)
            and parsed.scheme == "weixin"
            and parsed.netloc == "wxpay"
            and parsed.path in {"/bizpayurl", "/bizpayurl/up"}
            and bool(parsed.query)
            and not parsed.fragment
        )
    except ValueError:
        return False


class PostgresPaymentRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(factory)

    async def _payment(self, session: AsyncSession, tenant: UUID, order: UUID) -> PaymentRow | None:
        result = await session.scalar(
            select(PaymentRow)
            .where(
                PaymentRow.tenant_id == tenant,
                PaymentRow.order_id == order,
            )
            .with_for_update()
        )
        return result

    @_safe
    async def start(
        self,
        who: PurchaseScope,
        order_id: UUID,
        request_id: UUID,
        provider_key: str,
        *,
        account_key: str | None = None,
    ) -> PaymentView:
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            checkout = await self._db._owned_order(session, who, order_id)
            used = await session.scalar(
                select(PaymentRow.order_id).where(
                    PaymentRow.tenant_id == who.tenant_id,
                    PaymentRow.customer_id == who.customer_id,
                    PaymentRow.actor_subject == who.subject,
                    PaymentRow.request_id == request_id,
                )
            )
            if used is not None and used != order_id:
                raise PaymentError("PAYMENT_CONFLICT")
            old = await self._payment(session, who.tenant_id, order_id)
            if old is not None:
                if old.provider_key != provider_key:
                    raise PaymentError("PAYMENT_REVIEW_REQUIRED")
                return _view(old)
            order = await session.get(OrderRow, (who.tenant_id, order_id), with_for_update=True)
            assert order is not None
            now = await self._db._clock(session)
            if (
                order.status != "pending_payment"
                or checkout.reservation_status != "held"
                or checkout.expires_at <= now + timedelta(seconds=90)
            ):
                raise PaymentError("PAYMENT_INVALID")
            amount = order.total_amount_minor
            if order.currency != "CNY" or amount is None or not 0 < amount <= 100_000_000:
                raise PaymentError("PAYMENT_AMOUNT_UNSUPPORTED")
            name = str(checkout.items[0]["name"])
            description = name + (
                f"等{len(checkout.items)}种商品" if len(checkout.items) > 1 else ""
            )
            description = description.encode("utf-8")[:127].decode("utf-8", errors="ignore")
            row = PaymentRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                order_id=order_id,
                customer_id=who.customer_id,
                actor_subject=who.subject,
                request_id=request_id,
                provider_key=provider_key,
                channel_account_key=account_key,
                amount_minor=amount,
                currency="CNY",
                description=description,
                state="creating",
                cancel_requested=False,
                attempts=0,
                failures=0,
                created_at=now,
                updated_at=now,
                expires_at=checkout.expires_at,
                next_attempt_at=now,
            )
            session.add(row)
            await session.flush()
            return _view(row)

    @_safe
    async def get(self, who: PurchaseScope, order_id: UUID, provider_key: str) -> PaymentView:
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            await self._db._owned_order(session, who, order_id)
            row = await self._payment(session, who.tenant_id, order_id)
            if row is None:
                raise PaymentError("PAYMENT_NOT_FOUND")
            if row.provider_key != provider_key:
                raise PaymentError("PAYMENT_REVIEW_REQUIRED")
            return _view(row)

    @_safe
    async def cancel(self, who: PurchaseScope, order_id: UUID, provider_key: str) -> PaymentView:
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            await self._db._owned_order(session, who, order_id)
            row = await self._payment(session, who.tenant_id, order_id)
            if row is None:
                raise PaymentError("PAYMENT_NOT_FOUND")
            if row.provider_key != provider_key:
                raise PaymentError("PAYMENT_REVIEW_REQUIRED")
            if row.state not in {"paid", "expired"}:
                row.cancel_requested, row.cancel_reason = True, "user"
                row.next_attempt_at = row.updated_at = await self._db._clock(session)
            return _view(row)

    @_safe
    async def claim(self, provider_key: str) -> PaymentWork | None:
        async with self._db._transaction() as session:
            now = await self._db._clock(session)
            row = await session.scalar(
                select(PaymentRow)
                .where(
                    PaymentRow.provider_key == provider_key,
                    PaymentRow.state.in_(("creating", "open", "processing")),
                    PaymentRow.next_attempt_at <= now,
                    (PaymentRow.lease_until.is_(None) | (PaymentRow.lease_until <= now)),
                )
                .order_by(PaymentRow.next_attempt_at, PaymentRow.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            row.lease, row.lease_until = uuid4(), now + timedelta(seconds=45)
            row.attempts += 1
            if row.expires_at <= now and not row.cancel_requested:
                row.cancel_requested, row.cancel_reason = True, "expired"
            return PaymentWork(
                PaymentCommand(
                    row.id, row.amount_minor, row.currency, row.description, row.expires_at
                ),
                row.tenant_id,
                row.order_id,
                row.lease,
                row.cancel_requested,
                row.submitted_at is not None,
                row.code_url is not None,
            )

    async def _claimed(
        self, session: AsyncSession, work: PaymentWork
    ) -> tuple[CheckoutRow, PaymentRow] | None:
        checkout = await session.get(
            CheckoutRow, (work.tenant_id, work.order_id), with_for_update=True
        )
        if checkout is None:
            raise PaymentError("PAYMENT_STORAGE_UNAVAILABLE")
        row = await self._payment(session, work.tenant_id, work.order_id)
        if row is None or row.id != work.command.payment_id or row.lease != work.lease:
            return None
        return checkout, row

    @_safe
    async def mark_submitted(self, work: PaymentWork) -> bool:
        async with self._db._transaction() as session:
            current = await self._claimed(session, work)
            if current is None:
                return False
            _, row = current
            now = await self._db._clock(session)
            if row.cancel_requested or row.expires_at <= now + timedelta(seconds=90):
                if not row.cancel_requested:
                    row.cancel_requested, row.cancel_reason = True, "expired"
                row.lease = row.lease_until = None
                row.next_attempt_at = now
                return False
            if row.submitted_at is None:
                row.submitted_at = now
            return True

    async def _consume(
        self, session: AsyncSession, checkout: CheckoutRow, payment: PaymentRow
    ) -> bool:
        order = await session.get(
            OrderRow, (checkout.tenant_id, checkout.order_id), with_for_update=True
        )
        assert order is not None
        if order.status != "pending_payment" or checkout.reservation_status != "held":
            return False
        lines = (
            await session.scalars(
                select(StockReservationRow)
                .where(
                    StockReservationRow.tenant_id == checkout.tenant_id,
                    StockReservationRow.order_id == checkout.order_id,
                )
                .order_by(StockReservationRow.product_id)
            )
        ).all()
        if not lines:
            raise PaymentError("PAYMENT_STORAGE_UNAVAILABLE")
        owner = PurchaseScope(checkout.tenant_id, checkout.customer_id, checkout.actor_subject)
        for line in lines:
            stock = await session.get(
                InventoryRow, (line.tenant_id, line.product_id), with_for_update=True
            )
            if stock is None or stock.reserved < line.quantity or stock.on_hand < line.quantity:
                raise PaymentError("PAYMENT_STORAGE_UNAVAILABLE")
            await self._db._event(
                session,
                owner,
                stock,
                checkout.trace_id,
                "consume",
                -line.quantity,
                -line.quantity,
                order_no=order.order_no,
            )
        order.status, checkout.reservation_status = "paid", "consumed"
        payment.state = "paid"
        from ecommerce_agent.infrastructure.database.merchant_notification_models import (
            MerchantOrderNotificationRow,
        )

        session.add(
            MerchantOrderNotificationRow(
                tenant_id=checkout.tenant_id,
                order_id=checkout.order_id,
                occurred_at=await self._db._clock(session),
            )
        )
        return True

    @_safe
    async def apply(self, work: PaymentWork, snapshot: ProviderSnapshot) -> None:
        async with self._db._transaction() as session:
            current = await self._claimed(session, work)
            if current is None:
                return
            checkout, row = current
            await self.apply_locked(session, checkout, row, snapshot)

    async def apply_locked(
        self,
        session: AsyncSession,
        checkout: CheckoutRow,
        row: PaymentRow,
        snapshot: ProviderSnapshot,
    ) -> None:
        """Settle verified channel state inside an existing checkout/payment transaction."""
        now = await self._db._clock(session)
        row.lease = row.lease_until = None
        row.updated_at, row.next_attempt_at = now, now + timedelta(seconds=10)
        row.failures, row.failure_code = 0, None
        mismatch = (
            snapshot.trade_no != row.id.hex
            or (snapshot.amount_minor is not None and snapshot.amount_minor != row.amount_minor)
            or (snapshot.currency is not None and snapshot.currency != row.currency)
        )
        if mismatch or snapshot.state == "review":
            row.state, row.failure_code = "review", "PAYMENT_REVIEW_REQUIRED"
            return
        if snapshot.state == "paid":
            if (
                snapshot.amount_minor != row.amount_minor
                or snapshot.currency != row.currency
                or not snapshot.transaction_id
                or len(snapshot.transaction_id) > 80
            ):
                row.state, row.failure_code = "review", "PAYMENT_VERIFICATION_FAILED"
                return
            duplicate = await session.scalar(
                select(PaymentRow.id).where(
                    PaymentRow.provider_key == row.provider_key,
                    PaymentRow.transaction_id == snapshot.transaction_id,
                    PaymentRow.id != row.id,
                )
            )
            if duplicate is not None or not await self._consume(session, checkout, row):
                row.state, row.failure_code = "review", "PAYMENT_REVIEW_REQUIRED"
                return
            row.transaction_id = snapshot.transaction_id
            if snapshot.paid_at is not None and row.channel_paid_at is None:
                row.channel_paid_at = snapshot.paid_at
            row.code_url = None
        elif snapshot.state == "closed" or (
            snapshot.state == "missing"
            and row.submitted_at is None
            and (row.cancel_requested or row.expires_at <= now)
        ):
            reason = cast(Literal["user", "expired"], row.cancel_reason or "expired")
            await self._db._release(
                session, checkout, reason, checkout.trace_id, payment_verified=True
            )
            row.state, row.code_url = "expired", None
        elif snapshot.state == "missing":
            if row.cancel_requested or row.expires_at <= now:
                # A timed-out create may still have reached the channel. A missing
                # query alone must never release submitted payment inventory.
                row.state, row.failure_code = "review", "PAYMENT_REVIEW_REQUIRED"
            else:
                row.state, row.next_attempt_at = "creating", now + timedelta(seconds=5)
        else:
            row.state = snapshot.state
            if snapshot.code_url is not None:
                if not _valid_code_url(snapshot.code_url):
                    row.state, row.failure_code = "review", "PAYMENT_VERIFICATION_FAILED"
                else:
                    row.code_url = snapshot.code_url
        await session.flush()

    @_safe
    async def fail(self, work: PaymentWork, code: PaymentFailure) -> None:
        async with self._db._transaction() as session:
            current = await self._claimed(session, work)
            if current is None:
                return
            _, row = current
            now = await self._db._clock(session)
            row.failures += 1
            row.failure_code, row.updated_at = code, now
            row.lease = row.lease_until = None
            row.next_attempt_at = now + timedelta(seconds=min(60, 2 ** min(row.failures, 6)))
            if now > row.expires_at + timedelta(hours=24):
                row.state, row.failure_code = "review", "PAYMENT_REVIEW_REQUIRED"

    @_safe
    async def notify(self, provider_key: str, notice: PaymentNotification) -> bool:
        try:
            payment_id = UUID(hex=notice.trade_no)
        except ValueError:
            return False
        async with self._db._transaction() as session:
            identity = (
                await session.execute(
                    select(PaymentRow.tenant_id, PaymentRow.order_id).where(
                        PaymentRow.id == payment_id,
                        PaymentRow.provider_key == provider_key,
                    )
                )
            ).one_or_none()
            if identity is None:
                return False
            await session.get(
                CheckoutRow, (identity.tenant_id, identity.order_id), with_for_update=True
            )
            row = await self._payment(session, identity.tenant_id, identity.order_id)
            assert row is not None
            if notice.amount_minor != row.amount_minor or notice.currency != row.currency:
                raise PaymentError("PAYMENT_VERIFICATION_FAILED")
            existing = await session.get(PaymentEventRow, (provider_key, notice.event_id))
            if existing is not None:
                if existing.payment_id != payment_id or existing.digest != notice.digest:
                    raise PaymentError("PAYMENT_CONFLICT")
                return True
            count = await session.scalar(
                select(func.count())
                .select_from(PaymentEventRow)
                .where(
                    PaymentEventRow.payment_id == payment_id,
                )
            )
            if (count or 0) >= 1000:
                raise PaymentError("PAYMENT_STORAGE_UNAVAILABLE")
            now = await self._db._clock(session)
            session.add(
                PaymentEventRow(
                    provider_key=provider_key,
                    event_id=notice.event_id,
                    payment_id=payment_id,
                    digest=notice.digest,
                    received_at=now,
                )
            )
            if row.state != "paid":
                row.state, row.next_attempt_at = "processing", now
            return True
