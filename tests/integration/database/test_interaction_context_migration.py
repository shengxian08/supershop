import asyncio
from uuid import UUID

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success


async def legacy_run(database_url: str) -> UUID:
    owner = await seed_owner(database_url)
    engine = create_async_engine(database_url)
    try:
        store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
        started = await store.begin_run(command(owner))
        await store.finish_run(owner, success(started.run.run_id, "原问题", "原回答"))
        return started.run.run_id
    finally:
        await engine.dispose()


async def assert_legacy_run(database_url: str, run_id: UUID, *, upgraded: bool) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            row = (await connection.execute(text(
                "SELECT status,model_step_count,tool_call_count,request_fingerprint "
                "FROM agent_runs WHERE id=:id"
            ), {"id": run_id})).one()
            assert tuple(row) == ("succeeded", 1, 0, "a" * 64)
            messages = tuple((await connection.execute(text(
                "SELECT content FROM conversation_turns WHERE run_id=:id ORDER BY sequence_no"
            ), {"id": run_id})).scalars())
            assert messages == ("原问题", "原回答")
            if upgraded:
                assert tuple((await connection.execute(text(
                    "SELECT ui_context,workflow_plan FROM agent_runs WHERE id=:id"
                ), {"id": run_id})).one()) == (None, None)
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_interaction_upgrade_preserves_populated_runs_and_has_no_metadata_drift(
    postgres_url: str,
) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    alembic_command.upgrade(config, "head")
    run_id = asyncio.run(legacy_run(postgres_url))
    try:
        alembic_command.downgrade(config, "20261013_0041")
        asyncio.run(assert_legacy_run(postgres_url, run_id, upgraded=False))
        alembic_command.upgrade(config, "head")
        asyncio.run(assert_legacy_run(postgres_url, run_id, upgraded=True))
        alembic_command.check(config)
    finally:
        alembic_command.upgrade(config, "head")
