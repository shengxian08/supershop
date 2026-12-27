import asyncio
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from ecommerce_agent.portfolio.fixtures import PORTFOLIO_PRODUCT_ID


@pytest.mark.integration
def test_catalog_upgrade_preserves_legacy_products_and_historical_order_prices(
    postgres_url: str,
) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    command.upgrade(config, "head")

    async def clear_unrelated_test_data() -> None:
        # This test shares an ephemeral PostgreSQL container with business tests.
        # Its legacy fixture is seeded below; unrelated real-style refund states
        # must not be downgraded into schemas that cannot represent them.
        engine = create_async_engine(postgres_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
        finally:
            await engine.dispose()

    asyncio.run(clear_unrelated_test_data())
    command.downgrade(config, "20260912_0008")
    tenant, customer, order, active, inactive = [uuid4() for _ in range(5)]

    async def seed() -> None:
        engine = create_async_engine(postgres_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO tenants(id) VALUES (:id)"), {"id": tenant}
                )
                await connection.execute(
                    text("INSERT INTO customers(tenant_id,id) VALUES (:tenant,:customer)"),
                    {"tenant": tenant, "customer": customer},
                )
                for product_id, enabled, price in [(active, True, 12900), (inactive, False, 9900)]:
                    await connection.execute(
                        text(
                            "INSERT INTO products(tenant_id,id,sku,name,description,price_minor,"
                            "currency,is_active) VALUES (:tenant,:id,:sku,'Legacy','Description',"
                            ":price,'CNY',:active)"
                        ),
                        {
                            "tenant": tenant,
                            "id": product_id,
                            "sku": str(product_id),
                            "price": price,
                            "active": enabled,
                        },
                    )
                await connection.execute(
                    text(
                        "INSERT INTO orders(tenant_id,id,customer_id,order_no,status,created_at,"
                        "currency,total_amount_minor) VALUES (:tenant,:id,:customer,:no,'paid',"
                        "now(),'CNY',7900)"
                    ),
                    {"tenant": tenant, "id": order, "customer": customer, "no": str(order)},
                )
                await connection.execute(
                    text(
                        "INSERT INTO order_items(tenant_id,order_id,line_no,sku_snapshot,"
                        "product_name_snapshot,quantity,unit_price_minor) "
                        "VALUES (:tenant,:order,1,:sku,'Historical name',1,7900)"
                    ),
                    {"tenant": tenant, "order": order, "sku": str(active)},
                )
        finally:
            await engine.dispose()

    async def verify() -> None:
        engine = create_async_engine(postgres_url)
        try:
            async with engine.connect() as connection:
                rows = (
                    (
                        await connection.execute(
                            text(
                                "SELECT p.id,p.is_active,p.price_minor,p.version,"
                                "p.published_revision,d.price_minor AS draft_price,d.revision "
                                "FROM products p JOIN product_drafts d "
                                "ON p.tenant_id=d.tenant_id AND p.id=d.product_id "
                                "WHERE p.tenant_id=:tenant"
                            ),
                            {"tenant": tenant},
                        )
                    )
                    .mappings()
                    .all()
                )
                by_id = {row["id"]: row for row in rows}
                assert set(by_id) == {active, inactive}
                assert by_id[active]["is_active"] is True
                assert by_id[active]["published_revision"] == 1
                assert by_id[inactive]["is_active"] is False
                assert by_id[inactive]["published_revision"] is None
                for product_id, price in [(active, 12900), (inactive, 9900)]:
                    assert by_id[product_id]["price_minor"] == price
                    assert by_id[product_id]["draft_price"] == price
                    assert by_id[product_id]["version"] == by_id[product_id]["revision"] == 1
                assert (
                    await connection.scalar(
                        text("SELECT unit_price_minor FROM order_items WHERE tenant_id=:tenant"),
                        {"tenant": tenant},
                    )
                    == 7900
                )
                assert (
                    await connection.scalar(
                        text("SELECT count(*) FROM catalog_memberships WHERE tenant_id=:tenant"),
                        {"tenant": tenant},
                    )
                    == 0
                )
                assert (
                    await connection.scalar(
                        text("SELECT count(*) FROM product_audit_events WHERE tenant_id=:tenant"),
                        {"tenant": tenant},
                    )
                    == 0
                )
        finally:
            await engine.dispose()

    asyncio.run(seed())
    command.upgrade(config, "head")
    asyncio.run(verify())
    command.check(config)


@pytest.mark.integration
def test_category_upgrade_backfills_only_portfolio_earphone(postgres_url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    command.upgrade(config, "head")

    async def prepare() -> tuple[object, object]:
        engine = create_async_engine(postgres_url)
        tenant, other = uuid4(), uuid4()
        try:
            async with engine.begin() as connection:
                await connection.execute(text("TRUNCATE tenants CASCADE"))
        finally:
            await engine.dispose()
        return tenant, other

    tenant, other = asyncio.run(prepare())
    command.downgrade(config, "20260925_0032")

    async def seed_and_snapshot() -> dict[object, tuple[object, ...]]:
        engine = create_async_engine(postgres_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO tenants(id) VALUES (:tenant)"), {"tenant": tenant}
                )
                for product_id, sku, price in (
                    (PORTFOLIO_PRODUCT_ID, "QL-ANC-01", 29900),
                    (other, "OTHER-01", 9900),
                ):
                    values = {"tenant": tenant, "id": product_id, "sku": sku, "price": price}
                    await connection.execute(
                        text("INSERT INTO products(tenant_id,id,sku,name,description,price_minor,"
                             "currency,is_active,version,published_revision,images) "
                             "VALUES (:tenant,:id,:sku,'Name','Description',:price,'CNY',"
                             "true,3,2,'[{\"asset_id\":\"00000000-0000-4000-8000-000000000001\","
                             "\"alt\":\"Photo\"}]'::jsonb)"), values,
                    )
                    await connection.execute(
                        text("INSERT INTO product_drafts(tenant_id,product_id,name,description,"
                             "price_minor,currency,revision,images) VALUES (:tenant,:id,"
                             "'Name','Description',:price,'CNY',4,"
                             "'[{\"asset_id\":\"00000000-0000-4000-8000-000000000001\","
                             "\"alt\":\"Photo\"}]'::jsonb)"), values,
                    )
                    await connection.execute(
                        text("INSERT INTO inventory(tenant_id,product_id,on_hand,reserved,version) "
                             "VALUES (:tenant,:id,7,2,5)"), values,
                    )
                return await snapshot(connection)
        finally:
            await engine.dispose()

    async def snapshot(connection: AsyncConnection) -> dict[object, tuple[object, ...]]:
        rows = (await connection.execute(text(
            "SELECT p.id,p.price_minor,p.version,p.images,d.price_minor,d.revision,d.images,"
            "i.on_hand,i.reserved,i.version FROM products p "
            "JOIN product_drafts d ON (p.tenant_id=d.tenant_id AND p.id=d.product_id) "
            "JOIN inventory i ON (p.tenant_id=i.tenant_id AND p.id=i.product_id) "
            "WHERE p.tenant_id=:tenant"
        ), {"tenant": tenant})).all()
        return {row[0]: tuple(row[1:]) for row in rows}

    before = asyncio.run(seed_and_snapshot())
    command.upgrade(config, "head")

    async def verify() -> None:
        engine = create_async_engine(postgres_url)
        try:
            async with engine.connect() as connection:
                assert await snapshot(connection) == before
                rows = (await connection.execute(text(
                    "SELECT p.id,p.category,d.category AS draft_category FROM products p "
                    "JOIN product_drafts d ON (p.tenant_id=d.tenant_id AND p.id=d.product_id) "
                    "WHERE p.tenant_id=:tenant"
                ), {"tenant": tenant})).mappings().all()
                categories = {row["id"]: (row["category"], row["draft_category"]) for row in rows}
                assert categories == {
                    PORTFOLIO_PRODUCT_ID: ("digital", "digital"),
                    other: ("other", "other"),
                }
        finally:
            await engine.dispose()

    asyncio.run(verify())
    command.check(config)
