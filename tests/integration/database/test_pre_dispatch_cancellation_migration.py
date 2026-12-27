"""Populated 0047 upgrade preserves receipts and paid/manual aftersale history."""

import asyncio

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from tests.integration.commerce.test_aftersales import requested
from tests.integration.modules.catalog.test_catalog_management import factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_populated_pre_dispatch_cancellation_upgrade_is_additive(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str,
) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", migrated_postgres_url)
    await requested(factory, service)
    tables = ("orders", "payments", "purchase_receipts", "aftersales", "aftersale_receipts",
              "inventory", "inventory_events", "stock_reservations")

    async def snapshot() -> dict[str, list[dict[str, object]]]:
        async with factory() as session:
            return {table: list(await session.scalars(text(
                f"SELECT to_jsonb(t) FROM {table} t ORDER BY to_jsonb(t)::text"
            ))) for table in tables}

    await asyncio.to_thread(command.downgrade, config, "20261023_0047")
    before = await snapshot()
    assert before["aftersales"] and before["purchase_receipts"]
    await asyncio.to_thread(command.upgrade, config, "head")
    after = await snapshot()
    for table in tables:
        if table == "aftersales":
            assert after[table] == [
                {**row, "cancelled_before_dispatch": False} for row in before[table]
            ]
        else:
            assert after[table] == before[table]
    assert all(row["kind"] != "cancel" for row in after["purchase_receipts"])
