from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from tests.integration.operations.test_checkpoint_roundtrip import database

__all__ = ["database"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_upgrade_existing_database_has_empty_books_and_matches_models(
    database: tuple[str, str],
) -> None:
    url, _ = database
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    await owned_thread(command.downgrade, config, "20260913_0028")
    engine = create_async_engine(url)
    tenant = uuid4()
    try:
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO tenants(id) VALUES (:id)"), {"id": tenant})
        await owned_thread(command.upgrade, config, "head")
        await owned_thread(command.check, config)
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT id FROM tenants WHERE id=:id"), {"id": tenant})
                == tenant
            )
            assert await connection.scalar(text("SELECT count(*) FROM customer_address_books")) == 0
            assert (
                await connection.scalar(text("SELECT count(*) FROM customer_address_receipts")) == 0
            )
    finally:
        await engine.dispose()
