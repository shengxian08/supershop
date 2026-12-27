import pytest
from alembic import command as migrations
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from ecommerce_agent.sessions.models import StartedRun
from tests.integration.operations.test_checkpoint_roundtrip import database
from tests.integration.sessions.test_session_store import command, seed_owner

__all__ = ["database"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_cart_progress_upgrade_rejects_unknown_and_downgrades_existing_run(
    database: tuple[str, str],
) -> None:
    url, _ = database
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    who = await seed_owner(url)
    engine = create_async_engine(url)
    try:
        run = await PostgresSessionStore(
            async_sessionmaker(engine),
            run_timeout_seconds=300,
        ).begin_run(command(who))
        assert isinstance(run, StartedRun)
        # Preserve the legacy row across the downgrade without querying it with a newer ORM.
        await owned_thread(migrations.downgrade, config, "20260913_0029")
        await owned_thread(migrations.upgrade, config, "head")
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_runs SET stage='tool', tool_name='get_cart'",
                )
            )
        async with engine.begin() as connection:
            with pytest.raises(IntegrityError):
                async with connection.begin_nested():
                    await connection.execute(text("UPDATE agent_runs SET tool_name='arbitrary'"))
        await owned_thread(migrations.downgrade, config, "20260913_0029")
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT id, stage, tool_name FROM agent_runs",
                    )
                )
            ).all()
            assert [tuple(row) for row in rows] == [(run.run.run_id, "tool", None)]
        await owned_thread(migrations.upgrade, config, "head")
        await owned_thread(migrations.check, config)
    finally:
        await engine.dispose()
