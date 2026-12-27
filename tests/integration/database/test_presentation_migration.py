import asyncio
from io import StringIO
from uuid import UUID

import pytest
from alembic import command as migration
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.models import SessionOwner
from tests.integration.database.migration_data import clear_test_business_data
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success


async def seed(url: str) -> tuple[SessionOwner, UUID, UUID]:
    owner = await seed_owner(url)
    engine = create_async_engine(url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        started = await store.begin_run(command(owner))
        await store.finish_run(
            owner, success(started.run.run_id, "\u00a0first\n question\u3000", "answer")
        )
        second = await store.begin_run(command(owner, session_id=started.run.session_id))
        await store.finish_run(owner, success(second.run.run_id, "later question", "answer"))
        empty = await store.begin_run(command(owner))
        return owner, started.run.session_id, empty.run.session_id
    finally:
        await engine.dispose()


async def verify(url: str, owner: SessionOwner, session_id: UUID, empty_id: UUID) -> None:
    engine = create_async_engine(url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        assert (await store.get_session(owner, session_id)).title == "first question"
        assert (await store.get_session(owner, empty_id)).title is None
        assert all(
            t.presentation is None for t in (await store.list_turns(owner, session_id)).turns
        )
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("offline", [False, True])
def test_upgrade_backfills_only_first_completed_title_with_unicode_whitespace(
    postgres_url: str,
    offline: bool,
) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    migration.upgrade(config, "head")
    asyncio.run(clear_test_business_data(postgres_url))
    owner, session_id, empty_id = asyncio.run(seed(postgres_url))
    migration.downgrade(config, "20260904_0004")
    if offline:
        output = StringIO()
        offline_config = Config("alembic.ini", output_buffer=output)
        offline_config.set_main_option("sqlalchemy.url", postgres_url)
        migration.upgrade(offline_config, "20260904_0004:head", sql=True)
        asyncio.run(apply_offline(postgres_url, output.getvalue()))
    else:
        migration.upgrade(config, "head")
    asyncio.run(verify(postgres_url, owner, session_id, empty_id))
    migration.check(config)


async def apply_offline(url: str, script: str) -> None:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            raw = await connection.get_raw_connection()
            assert raw.driver_connection is not None
            await raw.driver_connection.execute(script)
    finally:
        await engine.dispose()
