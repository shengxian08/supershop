"""Database half of a maintenance checkpoint and an empty-target restore."""

from datetime import datetime
from pathlib import Path
from typing import cast

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Table, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ecommerce_agent.infrastructure.database.models import Base, ImageAssetRow, ImageBlobAttemptRow
from ecommerce_agent.infrastructure.database.recovery_models import RecoveryStateRow
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from ecommerce_agent.operations.checkpoints.contracts import (
    GUARD_TABLE,
    CheckpointError,
    CheckpointManifest,
)
from ecommerce_agent.operations.checkpoints.package import digest


def head_revision() -> str:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    if revision is None:
        raise CheckpointError("CHECKPOINT_SCHEMA")
    return revision


async def configure(connection: AsyncConnection) -> None:
    await connection.execute(text("SET LOCAL lock_timeout='5s'"))
    await connection.execute(text("SET LOCAL statement_timeout='900s'"))
    version = await connection.scalar(text("SELECT current_setting('server_version_num')::int"))
    if not isinstance(version, int) or version // 10000 != 16:
        raise CheckpointError("CHECKPOINT_POSTGRES_VERSION")


async def table_counts(connection: AsyncConnection) -> dict[str, int]:
    expected = set(Base.metadata.tables) | {"alembic_version"}
    actual = set(
        (
            await connection.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname='public'")
            )
        ).all()
    )
    if actual != expected:
        raise CheckpointError("CHECKPOINT_SCHEMA")
    if await connection.scalar(
        text(
            "SELECT count(*) FROM pg_namespace WHERE nspname NOT IN "
            "('public','information_schema') AND nspname NOT LIKE 'pg_%'"
        )
    ):
        raise CheckpointError("CHECKPOINT_SCHEMA")
    counts = {}
    for name in sorted(expected - {GUARD_TABLE}):
        counts[name] = int(
            await connection.scalar(text(f'SELECT count(*) FROM public."{name}"')) or 0
        )
    return counts


async def freeze_tables(connection: AsyncConnection) -> None:
    await configure(connection)
    names = sorted(set(Base.metadata.tables) | {"alembic_version"})
    await connection.execute(
        text("LOCK TABLE " + ", ".join(f'public."{name}"' for name in names) + " IN SHARE MODE")
    )


async def verify_assets(connection: AsyncConnection, storage: Path) -> None:
    async with connection.stream(
        select(
            ImageAssetRow.tenant_id,
            ImageAssetRow.blob_id,
            ImageAssetRow.byte_size,
            ImageAssetRow.sha256,
        ).where(ImageAssetRow.status == "ready")
    ) as rows:
        async for tenant, blob, size, expected in rows:
            path = storage / str(tenant) / (str(blob) + ".blob")
            observed = await owned_thread(digest, path)
            if (observed.size, observed.sha256) != (size, expected) or path.with_suffix(
                ".retired"
            ).exists():
                raise CheckpointError("CHECKPOINT_ASSET_MISMATCH")
            await owned_thread(digest, path.with_suffix(".lock"))
    async with connection.stream(
        select(ImageBlobAttemptRow.tenant_id, ImageBlobAttemptRow.blob_id).where(
            ImageBlobAttemptRow.deleted_at.is_not(None)
        )
    ) as rows:
        async for tenant, blob in rows:
            path = storage / str(tenant) / (str(blob) + ".retired")
            if (await owned_thread(digest, path)).size or path.with_suffix(".blob").exists():
                raise CheckpointError("CHECKPOINT_ASSET_MISMATCH")
            await owned_thread(digest, path.with_suffix(".lock"))


async def verify_database(
    connection: AsyncConnection, storage: Path, manifest: CheckpointManifest
) -> None:
    if (
        await connection.scalar(text("SELECT version_num FROM alembic_version"))
        != manifest.schema_revision
    ):
        raise CheckpointError("CHECKPOINT_SCHEMA")
    if await table_counts(connection) != manifest.table_counts:
        raise CheckpointError("CHECKPOINT_ROW_COUNTS")
    await verify_assets(connection, storage)


async def prepare_empty_target(engine: AsyncEngine, manifest: CheckpointManifest) -> None:
    async with engine.begin() as connection:
        await configure(connection)
        if await connection.scalar(
            text(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON "
                "c.relnamespace=n.oid WHERE n.nspname NOT LIKE 'pg_%' AND "
                "n.nspname<>'information_schema' AND c.relkind IN "
                "('r','p','v','m','S','f')"
            )
        ):
            raise CheckpointError("CHECKPOINT_TARGET_NOT_EMPTY")
        await connection.run_sync(cast(Table, RecoveryStateRow.__table__).create)
        now = cast(datetime, await connection.scalar(select(func.clock_timestamp())))
        await connection.execute(
            insert(RecoveryStateRow).values(
                id=1,
                checkpoint_id=manifest.checkpoint_id,
                state="restoring",
                created_at=now,
                manifest=manifest.model_dump(mode="json"),
                quarantined={},
            )
        )
