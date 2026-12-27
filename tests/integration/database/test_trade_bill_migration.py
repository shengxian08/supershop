"""A real 0023 -> 0024 upgrade must not invent channel dates for old payments."""

import asyncio
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from tests.integration.commerce.test_payments import PROVIDER, prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_old_paid_row_survives_upgrade_with_unknown_channel_facts(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
) -> None:
    _, repo, order, _ = await prepared(factory, service)
    paid = await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await repo.claim(PROVIDER)
    assert work is not None
    await repo.apply(work, ProviderSnapshot("paid", paid.payment_id.hex, 200, "CNY", "legacy"))
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", migrated_postgres_url)
    await asyncio.to_thread(command.downgrade, config, "20260913_0023")
    try:
        async with factory() as session:
            assert (
                await session.scalar(text("SELECT count(*) FROM payments WHERE state='paid'")) == 1
            )
            assert not await session.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM "
                    "information_schema.columns WHERE table_name='payments' "
                    "AND column_name='channel_paid_at')"
                )
            )
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    async with factory() as session:
        row = await session.get(PaymentRow, (MANAGER.tenant_id, paid.payment_id))
        assert row is not None and row.state == "paid" and row.amount_minor == 200
        assert row.channel_paid_at is None and row.channel_account_key is None
