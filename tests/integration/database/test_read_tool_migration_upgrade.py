import asyncio

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.database.migration_data import clear_test_business_data


async def insert_legacy_order(database_url: str) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(
                "INSERT INTO tenants (id) VALUES ('eeeeeeee-0000-0000-0000-000000000001')"
            ))
            await connection.execute(text(
                "INSERT INTO customers (tenant_id, id) VALUES "
                "('eeeeeeee-0000-0000-0000-000000000001', "
                "'eeeeeeee-0000-0000-0000-000000000101')"
            ))
            await connection.execute(text(
                "INSERT INTO orders (tenant_id, id, customer_id, order_no, status, created_at) "
                "VALUES ('eeeeeeee-0000-0000-0000-000000000001', "
                "'eeeeeeee-0000-0000-0000-000000000201', "
                "'eeeeeeee-0000-0000-0000-000000000101', "
                "'legacy-before-upgrade', 'paid', '2026-08-31T00:00:00Z')"
            ))
    finally:
        await engine.dispose()


async def assert_legacy_order_survived(database_url: str) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT order_no, status, currency, total_amount_minor FROM orders "
                "WHERE tenant_id = 'eeeeeeee-0000-0000-0000-000000000001' "
                "AND order_no = 'legacy-before-upgrade'"
            ))).one()
            assert tuple(row) == ("legacy-before-upgrade", "paid", None, None)
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_read_tool_migrations_preserve_populated_phase_1_6_database(postgres_url: str) -> None:
    """Exercise an upgrade of actual old rows, not only creation of an empty schema."""
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    asyncio.run(clear_test_business_data(postgres_url))
    command.downgrade(config, "base")
    command.upgrade(config, "20260831_0001")
    try:
        asyncio.run(insert_legacy_order(postgres_url))
        command.upgrade(config, "head")
        asyncio.run(assert_legacy_order_survived(postgres_url))
        command.check(config)
    finally:
        # The shared disposable database must be migrated for following test modules.
        command.upgrade(config, "head")
