import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.models import (
    ImageAssetAuditRow,
    ImageAssetRow,
    ImageBlobAttemptRow,
)
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.media.assets import AssetError, AssetScope
from ecommerce_agent.media.contracts import RasterImage
from tests.infrastructure.models.test_asset_raster import raster
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_failed_bytes_keep_quota_until_retired_and_retry_preserves_history(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    image = await PillowUploadNormalizer().normalize(
        RasterImage(data=raster(), media_type="image/png")
    )
    digest = hashlib.sha256(image.image.data).hexdigest()
    repo = PostgresImageAssetRepository(factory, max_bytes=len(image.image.data))
    blobs = FileBlobStore(tmp_path)
    assert MANAGER.subject is not None
    scope = AssetScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject)
    request = uuid4()
    ticket = await repo.reserve(scope, request, digest, image, digest)
    await blobs.put(ticket.blob, image.image.data, digest)
    await repo.fail(scope, ticket)
    with pytest.raises(AssetError) as caught:
        await repo.reserve(scope, request, digest, image, digest)
    assert caught.value.code == "ASSET_CAPACITY_EXCEEDED"
    assert await repo.cleanup_candidates() == ()  # Grace period for late file workers.
    async with factory.begin() as session:
        await session.execute(
            update(ImageBlobAttemptRow).values(created_at=datetime.now(UTC) - timedelta(minutes=11))
        )
    assert await repo.cleanup_candidates() == (ticket.blob,)
    await blobs.retire(ticket.blob)
    await repo.mark_retired(ticket.blob)
    assert await repo.cleanup_candidates() == ()
    replacement = await repo.reserve(scope, request, digest, image, digest)
    assert replacement.asset.asset_id == ticket.asset.asset_id
    assert replacement.blob != ticket.blob
    with pytest.raises(AssetError):
        await blobs.put(ticket.blob, image.image.data, digest)
    with pytest.raises(AssetError) as caught:
        await repo.complete(scope, ticket, uuid4())
    assert caught.value.code == "ASSET_UPLOAD_EXPIRED"
    await blobs.put(replacement.blob, image.image.data, digest)
    await repo.complete(scope, replacement, uuid4())
    async with factory.begin() as session:
        await session.execute(
            update(ImageBlobAttemptRow).values(created_at=datetime.now(UTC) - timedelta(minutes=11))
        )
    assert await repo.cleanup_candidates() == ()  # Published bytes are never candidates.
    with pytest.raises(AssetError):
        await repo.mark_retired(replacement.blob)


async def test_expired_reservation_is_retired_but_current_pending_is_preserved(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    image = await PillowUploadNormalizer().normalize(
        RasterImage(data=raster(), media_type="image/png")
    )
    digest = hashlib.sha256(image.image.data).hexdigest()
    repo = PostgresImageAssetRepository(factory)
    assert MANAGER.subject is not None
    scope = AssetScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject)
    current = await repo.reserve(scope, uuid4(), digest, image, digest)
    expired = await repo.reserve(scope, uuid4(), digest, image, digest)
    async with factory.begin() as session:
        await session.execute(
            update(ImageBlobAttemptRow).values(created_at=datetime.now(UTC) - timedelta(minutes=11))
        )
        await session.execute(
            update(ImageAssetRow)
            .where(ImageAssetRow.id == expired.asset.asset_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert await repo.cleanup_candidates() == (expired.blob,)
    with pytest.raises(AssetError) as caught:
        await repo.complete(scope, expired, uuid4())
    assert caught.value.code == "ASSET_UPLOAD_EXPIRED"
    blobs = FileBlobStore(tmp_path)
    await blobs.put(current.blob, image.image.data, digest)
    await repo.complete(scope, current, uuid4())
    from ecommerce_agent.infrastructure.media.cleanup import cleanup_image_blobs

    assert await cleanup_image_blobs(repo, blobs) == 1
    assert await cleanup_image_blobs(repo, blobs) == 0
    assert await blobs.get(current.blob, len(image.image.data), digest) == image.image.data


async def test_late_audit_failure_rolls_back_ready_transition(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    image = await PillowUploadNormalizer().normalize(
        RasterImage(data=raster(), media_type="image/png")
    )
    digest = hashlib.sha256(image.image.data).hexdigest()
    repo = PostgresImageAssetRepository(factory)
    assert MANAGER.subject is not None
    scope = AssetScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject)
    ticket = await repo.reserve(scope, uuid4(), digest, image, digest)
    await FileBlobStore(tmp_path).put(ticket.blob, image.image.data, digest)
    async with factory.begin() as session:
        await session.execute(
            text("ALTER TABLE image_asset_audit ADD CONSTRAINT test_fail_image_audit CHECK (false)")
        )
    try:
        with pytest.raises(AssetError) as caught:
            await repo.complete(scope, ticket, uuid4())
        assert caught.value.code == "ASSET_STORAGE_UNAVAILABLE"
        assert caught.value.__context__ is None and caught.value.__cause__ is None
        async with factory() as session:
            row = await session.get(ImageAssetRow, (scope.tenant_id, ticket.asset.asset_id))
            assert row is not None and row.status == "pending" and row.ready_at is None
            assert await session.scalar(select(func.count()).select_from(ImageAssetAuditRow)) == 0
        with pytest.raises(AssetError) as caught:
            await repo.get(scope, ticket.asset.asset_id)
        assert caught.value.code == "ASSET_NOT_FOUND"
    finally:
        async with factory.begin() as session:
            await session.execute(
                text("ALTER TABLE image_asset_audit DROP CONSTRAINT test_fail_image_audit")
            )
    assert (await repo.complete(scope, ticket, uuid4())).asset == ticket.asset
