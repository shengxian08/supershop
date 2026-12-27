from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.commerce.shopping import (
    CompareProducts,
    ProductFilter,
    PurchasePlan,
    PurchasePlanLine,
)
from ecommerce_agent.infrastructure.database.agent_shopping import AgentShoppingService
from ecommerce_agent.infrastructure.database.models import CustomerRow, ProductRow, TenantRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.security.actor import ActorContext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_pg_filters_quotes_and_current_stock_are_tenant_scoped(
    migrated_postgres_url: str,
) -> None:
    engine = create_async_engine(migrated_postgres_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tenant, customer, product, other = (uuid4() for _ in range(4))
    actor = ActorContext(tenant, customer, subject="public-fixture-customer")
    try:
        async with sessions.begin() as session:
            session.add(TenantRow(id=tenant))
            await session.flush()
            session.add(CustomerRow(tenant_id=tenant, id=customer))
            await session.flush()
            for id_, active in [(product, True), (other, False)]:
                session.add(
                    ProductRow(
                        tenant_id=tenant,
                        id=id_,
                        sku=str(id_),
                        name="公开桌灯",
                        description="已发布事实",
                        category="home",
                        price_minor=199,
                        currency="CNY",
                        is_active=active,
                        version=2,
                        published_revision=1,
                    )
                )
            await session.flush()
            session.add(
                InventoryRow(tenant_id=tenant, product_id=product, on_hand=4, reserved=1, version=2)
            )
        service = AgentShoppingService(sessions)
        page = await service.search(
            actor, ProductFilter(query="桌灯", category="home", currency="CNY", max_price_minor=200)
        )
        assert [p.product_id for p in page.items] == [product]
        assert page.items[0].available == 3
        quote = await service.quote(
            actor,
            PurchasePlan(lines=(PurchasePlanLine(product_id=product, quantity=3),), currency="CNY"),
        )
        assert quote.subtotal_minor == 597 and quote.stock_sufficient
        async with sessions.begin() as session:
            stock = await session.get(InventoryRow, (tenant, product))
            assert stock is not None
            stock.on_hand = 2
            stock.version += 1
        current = await service.quote(
            actor,
            PurchasePlan(lines=(PurchasePlanLine(product_id=product, quantity=3),), currency="CNY"),
        )
        assert not current.stock_sufficient
        with pytest.raises(PurchaseError):
            await service.compare(actor, CompareProducts(product_ids=(other,)))
        with pytest.raises(PurchaseError):
            await service.compare(
                ActorContext(uuid4(), customer, subject="public-fixture-customer"),
                CompareProducts(product_ids=(product,)),
            )
    finally:
        await engine.dispose()
