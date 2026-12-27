import asyncio
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.catalog_proposals import (
    PostgresCatalogProposalRepository,
)
from tests.integration.commerce.test_proposals import create_input, scope
from tests.integration.modules.catalog.test_catalog_management import factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_existing_proposal_survives_upgrade_without_inferred_source(
    factory: async_sessionmaker[AsyncSession], migrated_postgres_url: str
) -> None:
    repo = PostgresCatalogProposalRepository(factory)
    proposal = await repo.propose(scope(), uuid4(), uuid4(), create_input())
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", migrated_postgres_url)
    await asyncio.to_thread(command.downgrade, config, "20260913_0025")
    try:
        async with factory() as session:
            for table in ("catalog_proposals", "image_proposals", "dispatch_proposals"):
                assert not await session.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                        "WHERE table_name=:table AND column_name='source_run_id')"
                    ),
                    {"table": table},
                )
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    assert await repo.get(scope(), proposal.proposal_id) == proposal
    async with factory() as session:
        assert (
            await session.scalar(
                text("SELECT source_run_id FROM catalog_proposals WHERE id=:id"),
                {"id": proposal.proposal_id},
            )
            is None
        )
        for table in ("catalog_proposals", "image_proposals", "dispatch_proposals"):
            assert (
                await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_indexes WHERE tablename=:table "
                        "AND indexdef LIKE '%source_run_id%' AND indexdef LIKE '%WHERE%'"
                    ),
                    {"table": table},
                )
                == 1
            )
