"""Serialize migrations and refuse to modify a quarantined recovery target."""

import asyncio

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from ecommerce_agent.operations.deployment.configuration import DeploymentError
from ecommerce_agent.operations.deployment.privileges import _binding, provision_runtime


def upgrade(url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "head")


async def migrate(admin_url: str, runtime_url: str) -> dict[str, object]:
    engine = None
    try:
        admin, _ = _binding(admin_url, runtime_url)
        engine = create_async_engine(admin)
        async with asyncio.timeout(950), engine.begin() as connection:
            await connection.execute(text("SET LOCAL lock_timeout='5s'"))
            await connection.execute(text("SELECT pg_advisory_xact_lock(280913, 1)"))
            if await connection.scalar(
                text("SELECT to_regclass('public.operational_recovery_state')")
            ):
                await ensure_recovery_released(engine)
            await owned_thread(upgrade, admin_url)
            created = await provision_runtime(admin_url, runtime_url)
        return {"migrated": True, "runtime_role_created": created}
    except Exception:
        raise DeploymentError("DEPLOYMENT_MIGRATION_FAILED") from None
    finally:
        if engine is not None:
            await engine.dispose()
