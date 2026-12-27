import asyncio
from uuid import UUID

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.database.test_interaction_context_migration import legacy_run


async def check_saved_run(database_url: str, run_id: UUID, *, upgraded: bool) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT status,model_step_count,tool_call_count,request_fingerprint "
                "FROM agent_runs WHERE id=:id"
            ), {"id": run_id})).one()
            assert tuple(row) == ("succeeded", 1, 0, "a" * 64)
            if upgraded:
                assert await connection.scalar(text(
                    "SELECT reasoning_effort FROM agent_runs WHERE id=:id"
                ), {"id": run_id}) is None
            else:
                assert await connection.scalar(text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name='agent_runs' AND column_name='reasoning_effort'"
                )) == 0
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_nullable_effort_upgrade_preserves_saved_runs_without_metadata_drift(
    postgres_url: str,
) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    alembic_command.upgrade(config, "head")
    run_id = asyncio.run(legacy_run(postgres_url))
    try:
        alembic_command.downgrade(config, "20261014_0042")
        asyncio.run(check_saved_run(postgres_url, run_id, upgraded=False))
        alembic_command.upgrade(config, "head")
        asyncio.run(check_saved_run(postgres_url, run_id, upgraded=True))
        alembic_command.check(config)
    finally:
        alembic_command.upgrade(config, "head")
