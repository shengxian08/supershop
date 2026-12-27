"""Fail before creating provider clients/workers when a restored database is quarantined."""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from ecommerce_agent.infrastructure.database.recovery_models import RecoveryStateRow
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError


async def ensure_recovery_released(engine: AsyncEngine) -> None:
    try:
        async with asyncio.timeout(5), engine.connect() as connection:
            state = await connection.scalar(
                select(RecoveryStateRow.state).where(RecoveryStateRow.id == 1)
            )
            if state is not None and state != "released":
                raise CheckpointError("RECOVERY_REVIEW_REQUIRED")
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError("RECOVERY_GUARD_UNAVAILABLE") from None
