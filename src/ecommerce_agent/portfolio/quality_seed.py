"""Fixed order and refund evidence for the isolated portfolio quality profile."""
# ruff: noqa: RUF001

from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.agent_task_models import AgentPolicyRow
from ecommerce_agent.infrastructure.database.models import OrderItemRow, OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    StockReservationRow,
)
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CUSTOMER,
    PORTFOLIO_CUSTOMER_ID,
    PORTFOLIO_MERCHANT,
    PORTFOLIO_MERCHANT_ID,
    PORTFOLIO_PRODUCT_ID,
    PORTFOLIO_TENANT_ID,
)
from ecommerce_agent.portfolio.providers import SyntheticPaymentProvider
from ecommerce_agent.portfolio.seed import (
    _CREATED,
    _ORDER_ITEM_SNAPSHOT,
    _SHIPPING_SNAPSHOT,
    PortfolioSeedError,
)

QUALITY_FIXTURE_VERSION = "quality-fixtures-v1"
_CASES = (
    ("approved", "return_required", None),
    ("processing", "refund_processing", "processing"),
    ("refunded", "refunded", "succeeded"),
)
_TOTAL = 29_900


def _identity(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"{QUALITY_FIXTURE_VERSION}:{name}")


async def _ensure_order(
    session: AsyncSession, name: str, *, foreign: bool = False,
) -> tuple[UUID, UUID]:
    order_id = _identity(f"order:{name}")
    payment_id = _identity(f"payment:{name}")
    tenant = PORTFOLIO_TENANT_ID
    customer = PORTFOLIO_MERCHANT_ID if foreign else PORTFOLIO_CUSTOMER_ID
    subject = PORTFOLIO_MERCHANT.subject if foreign else PORTFOLIO_CUSTOMER.subject
    order_no = f"QUALITY-{name.upper()}-ORDER"
    status = "paid" if foreign else "delivered"
    created = _CREATED - timedelta(days=2)
    paid = created + timedelta(minutes=5)
    transaction = f"SYNTHETIC-QUALITY-{name.upper()}"
    order = await session.get(OrderRow, (tenant, order_id))
    if order is not None:
        checkout = await session.get(CheckoutRow, (tenant, order_id))
        payment = await session.get(PaymentRow, (tenant, payment_id))
        if (
            order.status != status or order.order_no != order_no or order.customer_id != customer
            or checkout is None or checkout.actor_subject != subject
            or checkout.reservation_status != "consumed"
            or payment is None or payment.state != "paid" or payment.transaction_id != transaction
        ):
            raise PortfolioSeedError("Quality order fixture differs from the fixed seed.")
        return order_id, payment_id

    session.add(OrderRow(
        tenant_id=tenant, id=order_id, customer_id=customer, order_no=order_no, status=status,
        created_at=created, currency="CNY", total_amount_minor=_TOTAL,
    ))
    await session.flush()
    session.add_all((
        OrderItemRow(
            tenant_id=tenant, order_id=order_id, line_no=1,
            sku_snapshot=_ORDER_ITEM_SNAPSHOT["sku"],
            product_name_snapshot=_ORDER_ITEM_SNAPSHOT["name"],
            quantity=1, unit_price_minor=_TOTAL,
        ),
        CheckoutRow(
            tenant_id=tenant, order_id=order_id, customer_id=customer, actor_subject=subject,
            trace_id=_identity(f"checkout:{name}"), shipping=_SHIPPING_SNAPSHOT,
            items=[_ORDER_ITEM_SNAPSHOT], created_at=created,
            expires_at=created + timedelta(days=3650), reservation_status="consumed",
        ),
        StockReservationRow(
            tenant_id=tenant, order_id=order_id, product_id=PORTFOLIO_PRODUCT_ID, quantity=1,
        ),
    ))
    await session.flush()
    session.add(PaymentRow(
        tenant_id=tenant, id=payment_id, order_id=order_id, customer_id=customer,
        actor_subject=subject, request_id=_identity(f"payment-request:{name}"),
        provider_key=SyntheticPaymentProvider.key,
        channel_account_key="portfolio-synthetic-account",
        channel_paid_at=paid, amount_minor=_TOTAL, currency="CNY", description="Synthetic fixture",
        state="paid", transaction_id=transaction, cancel_requested=False, attempts=1, failures=0,
        created_at=created, updated_at=paid, expires_at=created + timedelta(minutes=15),
        submitted_at=created + timedelta(minutes=1), next_attempt_at=paid,
    ))
    await session.flush()
    return order_id, payment_id


async def _ensure_case(
    session: AsyncSession, name: str, status: str, refund_state: str | None, index: int,
) -> None:
    order_id, payment_id = await _ensure_order(session, name)
    tenant = PORTFOLIO_TENANT_ID
    case_id = _identity(f"case:{name}")
    refund_id = _identity(f"refund:{name}")
    created = _CREATED + timedelta(minutes=-index)
    case = await session.get(AfterSaleRow, (tenant, case_id))
    refund = await session.get(RefundRow, (tenant, refund_id))
    if case is not None:
        if (
            case.status != status or case.order_id != order_id or case.payment_id != payment_id
            or case.customer_id != PORTFOLIO_CUSTOMER_ID
            or (refund.state if refund is not None else None) != refund_state
        ):
            raise PortfolioSeedError("Quality aftersale fixture differs from the fixed seed.")
        return

    session.add(AfterSaleRow(
        tenant_id=tenant, id=case_id, order_id=order_id, payment_id=payment_id,
        customer_id=PORTFOLIO_CUSTOMER_ID, actor_subject=PORTFOLIO_CUSTOMER.subject,
        order_no=f"QUALITY-{name.upper()}-ORDER", status=status, amount_minor=_TOTAL,
        currency="CNY",
        reason="合成售后质量评测", items=[_ORDER_ITEM_SNAPSHOT], return_required=True,
        return_instructions="合成退货说明", restocked=refund_state == "succeeded", version=2,
        created_at=created, updated_at=created,
    ))
    if refund_state is not None:
        await session.flush()
        session.add(RefundRow(
            tenant_id=tenant, id=refund_id, case_id=case_id, order_id=order_id,
            payment_id=payment_id, provider_key=SyntheticPaymentProvider.key,
            transaction_id=f"SYNTHETIC-QUALITY-{name.upper()}",
            total_minor=_TOTAL, refund_minor=_TOTAL, currency="CNY",
            approver_customer_id=PORTFOLIO_MERCHANT_ID, approver_subject=PORTFOLIO_MERCHANT.subject,
            state=refund_state, channel_refund_id=f"SYNTHETIC-REFUND-{name.upper()}",
            channel_accepted_at=created, submitted_at=created, attempts=1, failures=0,
            next_attempt_at=created, created_at=created, updated_at=created,
        ))


async def seed_quality_fixtures(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory.begin() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": QUALITY_FIXTURE_VERSION},
        )
        await _ensure_order(session, "foreign", foreign=True)
        for index, (name, status, refund_state) in enumerate(_CASES):
            await _ensure_case(session, name, status, refund_state, index)
        policy_id = _identity("aftersale-policy")
        if await session.get(AgentPolicyRow, (PORTFOLIO_TENANT_ID, policy_id)) is None:
            session.add(AgentPolicyRow(
                tenant_id=PORTFOLIO_TENANT_ID, id=policy_id, policy_key="quality-aftersales",
                version=1, title="商枢合成售后与退款政策", source=QUALITY_FIXTURE_VERSION,
                text=("用户可先核对商品、订单状态和申请理由。生成提案需要用户明确确认，"
                      "审核通过、退款已提交渠道与退款成功为不同状态。请以实际业务状态为准。"),
                effective_from=_CREATED, published=True, published_at=_CREATED,
                publisher_subject=PORTFOLIO_MERCHANT.subject,
            ))
