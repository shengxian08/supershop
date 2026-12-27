"""Demo checkout schedules synthetic payment within the order transaction."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseLine, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER
from ecommerce_agent.portfolio.providers import SyntheticPaymentProvider

PAYMENT_PROVIDER = SyntheticPaymentProvider.key
_ACCOUNT = "portfolio-synthetic-account"


async def enqueue_synthetic_payment(
    session: AsyncSession,
    who: PurchaseScope,
    checkout: CheckoutRow,
    request_id: UUID,
    now: datetime,
) -> None:
    """Enqueue only a fresh, owned, payable Demo order; callers own the transaction.

    Receipt replay is handled before this helper. Existing payment operations,
    including terminal or cancelled ones, are never replaced or restarted here.
    """
    if who != scope(PORTFOLIO_CUSTOMER) or (
        checkout.tenant_id != who.tenant_id
        or checkout.customer_id != who.customer_id
        or checkout.actor_subject != who.subject
    ):
        raise PurchaseError("PURCHASE_FORBIDDEN")
    order = await session.get(
        OrderRow, (who.tenant_id, checkout.order_id), with_for_update=True,
    )
    if order is None or order.customer_id != who.customer_id:
        raise PurchaseError("PURCHASE_FORBIDDEN")
    if (
        order.status != "pending_payment"
        or checkout.reservation_status != "held"
        or checkout.cancelled_reason is not None
        or checkout.expires_at <= now + timedelta(seconds=90)
    ):
        raise PurchaseError("ORDER_STATE_CONFLICT")
    amount = order.total_amount_minor
    lines = [PurchaseLine.model_validate(line) for line in checkout.items]
    if (
        order.currency != "CNY"
        or amount is None
        or not 0 < amount <= 100_000_000
        or not lines
        or any(
            line.currency != "CNY"
            or line.quantity < 1
            or line.unit_price_minor < 0
            or line.line_total_minor != line.unit_price_minor * line.quantity
            for line in lines
        )
        or sum(line.line_total_minor for line in lines) != amount
    ):
        raise PurchaseError("INVALID_PURCHASE", reason="amount")
    existing = await session.scalar(select(PaymentRow.id).where(
        PaymentRow.tenant_id == who.tenant_id,
        or_(
            PaymentRow.order_id == checkout.order_id,
            and_(
                PaymentRow.customer_id == who.customer_id,
                PaymentRow.actor_subject == who.subject,
                PaymentRow.request_id == request_id,
            ),
        ),
    ).with_for_update())
    if existing is not None:
        raise PurchaseError("PURCHASE_CONFLICT")
    description = lines[0].name
    if len(lines) > 1:
        description += f"等{len(lines)}种商品"
    session.add(PaymentRow(
        tenant_id=who.tenant_id,
        id=uuid4(),
        order_id=checkout.order_id,
        customer_id=who.customer_id,
        actor_subject=who.subject,
        request_id=request_id,
        provider_key=PAYMENT_PROVIDER,
        channel_account_key=_ACCOUNT,
        amount_minor=amount,
        currency="CNY",
        description=description.encode("utf-8")[:127].decode("utf-8", errors="ignore"),
        state="creating",
        cancel_requested=False,
        attempts=0,
        failures=0,
        created_at=now,
        updated_at=now,
        expires_at=checkout.expires_at,
        next_attempt_at=now,
    ))
    await session.flush()


class PostgresPortfolioPurchasingRepository(PostgresPurchasingRepository):
    async def _checkout_payment(
        self,
        session: AsyncSession,
        scope: PurchaseScope,
        checkout: CheckoutRow,
        request_id: UUID,
    ) -> None:
        await enqueue_synthetic_payment(
            session, scope, checkout,
            uuid5(request_id, "portfolio-cart-synthetic-payment"),
            await self._clock(session),
        )
