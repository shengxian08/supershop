from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow, ImageAssetRow
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import RasterImage
from tests.infrastructure.models.test_asset_raster import raster
from tests.integration.modules.catalog.test_catalog_management import FOREIGN, MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def service(factory: async_sessionmaker[AsyncSession], tmp_path: Path) -> ImageAssetService:
    return ImageAssetService(
        PostgresImageAssetRepository(factory), FileBlobStore(tmp_path), PillowUploadNormalizer()
    )


async def test_real_upload_private_read_restart_and_exact_replay(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    app = service(factory, tmp_path)
    request = uuid4()
    image = RasterImage(data=raster(), media_type="image/png")
    result = await app.upload(
        actor=MANAGER, client_request_id=request, trace_id=uuid4(), image=image
    )
    assert result.asset.width == 30 and not result.replayed
    restored = service(factory, tmp_path)
    replay = await restored.upload(
        actor=MANAGER, client_request_id=request, trace_id=uuid4(), image=image
    )
    assert replay.asset == result.asset and replay.replayed
    assert (await restored.content(actor=MANAGER, asset_id=result.asset.asset_id)).data
    with pytest.raises(AssetError) as caught:
        await restored.content(actor=FOREIGN, asset_id=result.asset.asset_id)
    assert caught.value.code == "ASSET_NOT_FOUND"
    with pytest.raises(AssetError) as caught:
        await restored.upload(
            actor=MANAGER,
            client_request_id=request,
            trace_id=uuid4(),
            image=RasterImage(data=raster("JPEG"), media_type="image/jpeg"),
        )
    assert caught.value.code == "ASSET_CONFLICT"
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.actor_subject == MANAGER.subject,
            )
            .values(is_active=False)
        )
    with pytest.raises(AssetError) as caught:
        await restored.upload(
            actor=MANAGER, client_request_id=request, trace_id=uuid4(), image=image
        )
    assert caught.value.code == "ASSET_FORBIDDEN"


async def test_quota_reservation_and_storage_failure_never_expose_ready_asset(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    repo = PostgresImageAssetRepository(factory, max_assets=1)
    app = ImageAssetService(repo, FileBlobStore(tmp_path), PillowUploadNormalizer())
    image = RasterImage(data=raster(), media_type="image/png")
    await app.upload(actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(), image=image)
    with pytest.raises(AssetError) as caught:
        await app.upload(actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(), image=image)
    assert caught.value.code == "ASSET_CAPACITY_EXCEEDED"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ImageAssetRow)) == 1


async def test_failed_file_write_retry_replaces_blob_attempt(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    app = service(factory, tmp_path)
    original = app._blobs.put
    once = True

    async def fail_once(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal once
        await original(*args, **kwargs)
        if once:
            once = False
            raise AssetError("ASSET_STORAGE_UNAVAILABLE")

    app._blobs.put = fail_once  # type: ignore[method-assign]
    request = uuid4()
    image = RasterImage(data=raster(), media_type="image/png")
    with pytest.raises(AssetError):
        await app.upload(actor=MANAGER, client_request_id=request, trace_id=uuid4(), image=image)
    async with factory() as session:
        row = (await session.scalars(select(ImageAssetRow))).one()
        assert row.status == "failed"
        old_blob = row.blob_id
    result = await app.upload(
        actor=MANAGER, client_request_id=request, trace_id=uuid4(), image=image
    )
    assert result.asset.asset_id == row.id
    async with factory() as session:
        current = (await session.scalars(select(ImageAssetRow))).one()
        assert current.blob_id != old_blob and current.status == "ready"
    assert await app.content(actor=MANAGER, asset_id=row.id)
