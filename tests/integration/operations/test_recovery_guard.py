from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.infrastructure.database.recovery_models import RecoveryStateRow
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_normal_database_allowed_but_restored_database_requires_review(
    migrated_postgres_url: str,
) -> None:
    engine = create_async_engine(migrated_postgres_url)
    try:
        await ensure_recovery_released(engine)
        async with engine.begin() as connection:
            await connection.execute(
                insert(RecoveryStateRow).values(
                    id=1,
                    checkpoint_id=uuid4(),
                    state="restoring",
                    created_at=datetime.now(UTC),
                    manifest={},
                    quarantined={},
                )
            )
        with pytest.raises(CheckpointError, match="RECOVERY_REVIEW_REQUIRED"):
            await ensure_recovery_released(engine)
    finally:
        async with engine.begin() as connection:
            await connection.execute(delete(RecoveryStateRow))
        await engine.dispose()
