import asyncio

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
from tests.integration.sessions.test_execution_steps import factory, owner, started

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_old_run_survives_upgrade_without_fabricated_steps(
    factory: async_sessionmaker[AsyncSession], migrated_postgres_url: str
) -> None:
    run = await started(factory)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", migrated_postgres_url)
    await asyncio.to_thread(command.downgrade, config, "20260913_0026")
    try:
        async with factory() as session:
            assert await session.scalar(text("SELECT to_regclass('agent_run_steps')")) is None
            assert (
                await session.scalar(
                    text("SELECT count(*) FROM agent_runs WHERE id=:id"), {"id": run}
                )
                == 1
            )
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    assert (await PostgresStepStore(factory).read(owner(), run)).items == ()
    async with factory() as session:
        assert (
            await session.scalar(
                text("SELECT step_content_bytes FROM agent_runs WHERE id=:id"), {"id": run}
            )
            == 0
        )
