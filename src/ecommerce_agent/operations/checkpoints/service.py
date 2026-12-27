"""Maintenance-only encrypted backups and quarantined recovery to new targets."""

import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.infrastructure.database.recovery_models import RecoveryStateRow
from ecommerce_agent.infrastructure.media.file_lock import blob_lock
from ecommerce_agent.operations.checkpoints.archive import seal, unseal
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from ecommerce_agent.operations.checkpoints.contracts import (
    CheckpointError,
    CheckpointManifest,
    RecoveryStatus,
)
from ecommerce_agent.operations.checkpoints.database import (
    configure,
    freeze_tables,
    head_revision,
    prepare_empty_target,
    table_counts,
    verify_assets,
    verify_database,
)
from ecommerce_agent.operations.checkpoints.files import copy_storage, private_root, restore_storage
from ecommerce_agent.operations.checkpoints.package import digest, pack, unpack
from ecommerce_agent.operations.checkpoints.postgres import PgTools
from ecommerce_agent.operations.checkpoints.quarantine import quarantine_pending


def private_workspace(path: Path) -> Path:
    root = private_root(path)
    if os.name != "nt" and root.stat().st_mode & 0o077:
        raise CheckpointError("CHECKPOINT_PRIVATE_DIRECTORY")
    return root


async def backup(
    database_url: str,
    storage: Path,
    destination: Path,
    key: bytes,
    *,
    tools: PgTools | None = None,
    maintenance: bool = False,
) -> CheckpointManifest:
    if maintenance is not True:
        raise CheckpointError("CHECKPOINT_MAINTENANCE_REQUIRED")
    root, parent = private_root(storage), private_workspace(destination.parent)
    if parent.is_relative_to(root) or destination.exists():
        raise CheckpointError("CHECKPOINT_UNSAFE_PATH")
    client = tools or PgTools(database_url)
    engine = create_async_engine(database_url)
    try:
        await owned_thread(client.check)
        await ensure_recovery_released(engine)
        with tempfile.TemporaryDirectory(prefix=".checkpoint-", dir=parent) as directory:
            staging = Path(directory)
            with blob_lock(root / ".checkpoint.lock"):
                async with engine.connect() as base:
                    connection = await base.execution_options(isolation_level="REPEATABLE READ")
                    async with connection.begin():
                        await freeze_tables(connection)
                        counts = await table_counts(connection)
                        revision = head_revision()
                        actual_revision = await connection.scalar(
                            text("SELECT version_num FROM alembic_version")
                        )
                        if actual_revision != revision:
                            raise CheckpointError("CHECKPOINT_SCHEMA")
                        snapshot = await connection.scalar(select(func.pg_export_snapshot()))
                        if not isinstance(snapshot, str):
                            raise CheckpointError()
                        await owned_thread(client.dump, staging / "database.dump", snapshot)
                        entries = await owned_thread(copy_storage, root, staging)
                        await verify_assets(connection, staging / "images")
                        manifest = CheckpointManifest(
                            checkpoint_id=uuid4(),
                            created_at=cast(
                                datetime, await connection.scalar(select(func.clock_timestamp()))
                            ),
                            schema_revision=actual_revision,
                            files=(
                                await owned_thread(digest, staging / "database.dump"),
                                *entries,
                            ),
                            table_counts=counts,
                        )
            await owned_thread(pack, staging, manifest, staging / "archive.tar")
            await owned_thread(seal, staging / "archive.tar", destination, key)
            return manifest
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError("CHECKPOINT_BACKUP_FAILED") from None
    finally:
        await engine.dispose()


async def status(database_url: str) -> RecoveryStatus | None:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            row = (
                (
                    await connection.execute(
                        select(RecoveryStateRow.__table__).where(RecoveryStateRow.id == 1)
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            return RecoveryStatus.model_validate(
                {key: row[key] for key in RecoveryStatus.model_fields}
            )
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError("CHECKPOINT_DATABASE_UNAVAILABLE") from None
    finally:
        await engine.dispose()


async def restore(
    database_url: str, source: Path, storage: Path, key: bytes, *, tools: PgTools | None = None
) -> RecoveryStatus:
    parent = private_workspace(storage.parent)
    if storage.exists() or storage.is_symlink():
        raise CheckpointError("CHECKPOINT_TARGET_EXISTS")
    client = tools or PgTools(database_url)
    engine = create_async_engine(database_url)
    try:
        with tempfile.TemporaryDirectory(prefix=".recovery-", dir=parent) as directory:
            staging = Path(directory)
            await owned_thread(unseal, source, staging / "archive.tar", key)
            manifest = await owned_thread(unpack, staging / "archive.tar", staging / "content")
            if manifest.schema_revision != head_revision():
                raise CheckpointError("CHECKPOINT_SCHEMA")
            await owned_thread(client.check)
            await prepare_empty_target(engine, manifest)
            await owned_thread(client.restore, staging / "content/database.dump")
            (staging / "content/images").mkdir(mode=0o700, exist_ok=True)
            await owned_thread(restore_storage, staging / "content/images", storage)
            async with engine.begin() as connection:
                await configure(connection)
                await verify_database(connection, storage, manifest)
                await connection.execute(
                    update(RecoveryStateRow)
                    .where(RecoveryStateRow.id == 1)
                    .values(state="validated", validated_at=func.clock_timestamp())
                )
        result = await status(database_url)
        if result is None:
            raise CheckpointError()
        return result
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError("CHECKPOINT_RESTORE_FAILED") from None
    finally:
        await engine.dispose()


async def release(
    database_url: str, storage: Path, checkpoint_id: UUID, review_note: str
) -> RecoveryStatus:
    note = " ".join(review_note.split())
    if not 1 <= len(note) <= 2000:
        raise CheckpointError("CHECKPOINT_REVIEW_REQUIRED")
    root = private_root(storage)
    engine = create_async_engine(database_url)
    try:
        with blob_lock(root / ".checkpoint.lock"):
            async with engine.begin() as connection:
                await configure(connection)
                row = (
                    (
                        await connection.execute(
                            select(RecoveryStateRow.__table__)
                            .where(RecoveryStateRow.id == 1)
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                if (
                    row is None
                    or row["checkpoint_id"] != checkpoint_id
                    or row["state"] not in {"validated", "released"}
                ):
                    raise CheckpointError("CHECKPOINT_REVIEW_REQUIRED")
                if row["state"] == "released":
                    if row["review_note"] != note:
                        raise CheckpointError("CHECKPOINT_REVIEW_CONFLICT")
                else:
                    manifest = CheckpointManifest.model_validate(row["manifest"])
                    await verify_database(connection, root, manifest)
                    counts = await quarantine_pending(connection)
                    await connection.execute(
                        update(RecoveryStateRow)
                        .where(RecoveryStateRow.id == 1)
                        .values(
                            state="released",
                            released_at=func.clock_timestamp(),
                            review_note=note,
                            quarantined=counts,
                        )
                    )
        result = await status(database_url)
        if result is None:
            raise CheckpointError()
        return result
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError("CHECKPOINT_RELEASE_FAILED") from None
    finally:
        await engine.dispose()
