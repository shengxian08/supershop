from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, insert, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.recovery_models import RecoveryStateRow
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from ecommerce_agent.operations.checkpoints.database import head_revision
from tests.integration.operations.test_checkpoint_roundtrip import database

__all__ = ["database"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_upgrade_and_downgrade_cannot_remove_active_quarantine(
    database: tuple[str, str],
) -> None:
    url, _ = database
    engine = create_async_engine(url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    now = datetime.now(UTC)
    try:
        # SQL CHECK expressions must reject NULL notes, not pass via SQL's NULL semantics.
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    insert(RecoveryStateRow).values(
                        id=1,
                        checkpoint_id=uuid4(),
                        state="released",
                        created_at=now,
                        validated_at=now,
                        released_at=now,
                        review_note=None,
                        manifest={},
                        quarantined={},
                    )
                )
        async with engine.begin() as connection:
            await connection.execute(
                insert(RecoveryStateRow).values(
                    id=1,
                    checkpoint_id=uuid4(),
                    state="restoring",
                    created_at=now,
                    manifest={},
                    quarantined={},
                )
            )
        with pytest.raises(DBAPIError, match="RECOVERY_REVIEW_REQUIRED"):
            await owned_thread(command.downgrade, config, "20260913_0027")
        async with engine.begin() as connection:
            assert (
                await connection.scalar(text("SELECT state FROM operational_recovery_state"))
                == "restoring"
            )
            assert (
                await connection.scalar(text("SELECT version_num FROM alembic_version"))
                == head_revision()
            )
            await connection.execute(delete(RecoveryStateRow))
        await owned_thread(command.downgrade, config, "20260913_0027")
        await owned_thread(command.upgrade, config, "head")
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT count(*) FROM operational_recovery_state"))
                == 0
            )
    finally:
        await engine.dispose()
