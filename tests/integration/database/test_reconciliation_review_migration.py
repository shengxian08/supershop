import asyncio

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.reconciliation_reviews import (
    PostgresReconciliationReviewRepository,
)
from tests.integration.commerce.test_reconciliation_reviews import prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_0024_bill_snapshot_survives_review_upgrade_without_invented_findings(
    factory: async_sessionmaker[AsyncSession],
    migrated_postgres_url: str,
) -> None:
    report = await prepared(factory)
    repo = PostgresReconciliationReviewRepository(factory)
    original = await repo.detail(scope(MANAGER), report, 1)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", migrated_postgres_url)
    await asyncio.to_thread(command.downgrade, config, "20260913_0024")
    try:
        async with factory() as session:
            assert (
                await session.scalar(text("SELECT count(*) FROM trade_reconciliation_entries")) == 2
            )
            assert not await session.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
                    "WHERE table_name='reconciliation_review_cases')"
                )
            )
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    restored = await repo.detail(scope(MANAGER), report, 1)
    assert restored == original
    assert restored.item.review.version == 0 and restored.events == ()
