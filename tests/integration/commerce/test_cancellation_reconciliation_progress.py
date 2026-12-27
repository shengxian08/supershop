"""Blocked cancellation refunds cannot prevent unrelated accepted refunds."""

from itertools import count
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import (
    CartChange,
    CheckoutInput,
    InventoryAdjustment,
    scope,
)
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import RefundRow
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.commerce.test_purchasing import address, stocked
from tests.integration.modules.catalog.test_catalog_management import (
    MANAGER,
    create,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_blocked_cancellations_allow_progress_and_retry_after_wrap(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    who = scope(MANAGER)
    purchases, blocked_product = await stocked(factory, service, quantity=20)
    valid = (await create(service, sku="UNBLOCKED")).product
    await service.publish(
        actor=MANAGER, product_id=valid.product_id, expected_version=valid.version,
        client_request_id=uuid4(), trace_id=uuid4(),
    )
    await purchases.adjust(who, valid.product_id, InventoryAdjustment(
        client_request_id=uuid4(), expected_version=0, delta=1, reason="Initial stock",
    ), uuid4())

    # The valid order must follow a full batch of blocked orders in the scan.
    identifiers = count(100_000)
    monkeypatch.setattr(
        "ecommerce_agent.infrastructure.database.purchasing.uuid4",
        lambda: UUID(int=next(identifiers)),
    )
    payments = PostgresPaymentRepository(factory)
    aftersales = PostgresAfterSaleRepository(factory)
    orders = []
    for index in range(21):
        product = blocked_product if index < 20 else valid.product_id
        cart = await purchases.change_cart(who, CartChange(
            client_request_id=uuid4(), expected_version=index * 2,
            product_id=product, quantity=1,
        ), uuid4())
        order = await purchases.checkout(who, CheckoutInput(
            client_request_id=uuid4(), cart_version=cart.version,
            quote_digest=cart.quote_digest, shipping=address(),
        ), uuid4())
        await payments.start(who, order.order_id, uuid4(), PROVIDER)
        work = await payments.claim(PROVIDER)
        assert work is not None
        await aftersales.cancel_before_dispatch(
            who, order.order_id, uuid4(), uuid4(), PROVIDER,
        )
        # Payment wins the close race; the accepted cancellation now needs a refund.
        await payments.apply(work, ProviderSnapshot(
            "paid", work.command.trade_no, 100, "CNY", f"transaction-{index}",
        ))
        orders.append(order.order_id)

    # Ordinary stock replenishment can temporarily prevent restoring sold units.
    async with factory.begin() as session:
        await session.execute(update(InventoryRow).where(
            InventoryRow.tenant_id == who.tenant_id,
            InventoryRow.product_id == blocked_product,
        ).values(on_hand=1_000_000_000))

    assert await aftersales.reconcile_cancellations(PROVIDER) == 0
    assert await aftersales.reconcile_cancellations(PROVIDER) == 1
    assert (await purchases.order(who, orders[-1])).status == "refund_pending"
    assert (await purchases.order(who, orders[0])).status == "paid"

    # Reaching the end wraps the scan so a previously blocked order can recover.
    async with factory.begin() as session:
        await session.execute(update(InventoryRow).where(
            InventoryRow.tenant_id == who.tenant_id,
            InventoryRow.product_id == blocked_product,
        ).values(on_hand=0))
    assert await aftersales.reconcile_cancellations(PROVIDER) == 20
    assert await aftersales.reconcile_cancellations(PROVIDER) == 0
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 21
        inventory = await session.get(InventoryRow, (who.tenant_id, blocked_product))
        assert inventory is not None and inventory.on_hand == 20
