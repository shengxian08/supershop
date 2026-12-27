import asyncio

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_upgrade_restores_historical_paid_orders_once_without_changing_orders(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    before = await purchases.order(scope(MANAGER), order.order_id)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", migrated_postgres_url)
    try:
        await asyncio.to_thread(command.downgrade, config, "20261010_0039")
        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.upgrade, config, "head")
        page = await PostgresFulfillmentRepository(factory).notifications(scope(MANAGER))
        assert page.unread_count == 1 and len(page.items) == 1
        assert page.items[0].order.order_id == order.order_id
        assert await purchases.order(scope(MANAGER), order.order_id) == before
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
