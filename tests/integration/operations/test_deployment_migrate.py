from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.operations.deployment import migration
from ecommerce_agent.operations.deployment.configuration import DeploymentError

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_quarantined_database_is_rejected_before_alembic(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_async_engine(migrated_postgres_url)
    run = Mock()
    monkeypatch.setattr(migration, "upgrade", run)
    runtime = (
        make_url(migrated_postgres_url)
        .set(
            username="commerce_runtime_" + uuid4().hex[:10],
            password="synthetic-" + uuid4().hex,
        )
        .render_as_string(hide_password=False)
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO operational_recovery_state "
                    "(id, checkpoint_id, state, manifest, created_at, quarantined) "
                    "VALUES (1, :id, 'restoring', '{}'::jsonb, now(), '{}'::jsonb)"
                ),
                {"id": uuid4()},
            )
        with pytest.raises(DeploymentError):
            await migration.migrate(migrated_postgres_url, runtime)
        run.assert_not_called()
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT state FROM operational_recovery_state"))
                == "restoring"
            )
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM operational_recovery_state"))
        await engine.dispose()
