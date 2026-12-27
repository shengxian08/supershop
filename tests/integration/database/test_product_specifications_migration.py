import asyncio
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.database.migration_data import clear_test_business_data


async def insert_legacy_product(database_url: str, tenant: UUID, product: UUID) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("INSERT INTO tenants (id) VALUES (:tenant)"), {"tenant": tenant},
            )
            await connection.execute(text(
                "INSERT INTO products (tenant_id,id,sku,name,description,price_minor,currency,"
                "category,is_active,version,published_revision) VALUES "
                "(:tenant,:product,'LEGACY-SPECS','原有合成商品','未发布任何规格',29900,'CNY',"
                "'digital',true,4,2)"
            ), {"tenant": tenant, "product": product})
    finally:
        await engine.dispose()


async def assert_legacy_product_unchanged(database_url: str, tenant: UUID, product: UUID) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT sku,name,description,price_minor,currency,category,is_active,version,"
                "published_revision,specifications FROM products "
                "WHERE tenant_id=:tenant AND id=:product"
            ), {"tenant": tenant, "product": product})).one()
            assert tuple(row) == (
                "LEGACY-SPECS", "原有合成商品", "未发布任何规格", 29_900, "CNY", "digital",
                True, 4, 2, {},
            )
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_specification_upgrade_preserves_populated_legacy_catalog(postgres_url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    tenant, product = uuid4(), uuid4()
    asyncio.run(clear_test_business_data(postgres_url))
    command.downgrade(config, "base")
    command.upgrade(config, "20261004_0037")
    try:
        asyncio.run(insert_legacy_product(postgres_url, tenant, product))
        command.upgrade(config, "20261010_0038")
        asyncio.run(assert_legacy_product_unchanged(postgres_url, tenant, product))
        command.upgrade(config, "head")
        command.check(config)
    finally:
        command.upgrade(config, "head")
