from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import ImageMediaType, RasterImage
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
    SqlAlchemyCatalogManagementRepository,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_storefront import (
    SqlAlchemyStorefrontRepository,
)
from ecommerce_agent.modules.catalog.management import CatalogManagementError, ProductImageReference
from tests.infrastructure.models.test_asset_raster import raster
from tests.integration.commerce.test_image_assets import service
from tests.integration.modules.catalog.test_catalog_management import FOREIGN, MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class Content(TypedDict):
    name: str
    description: str
    price_minor: int
    currency: str


async def test_product_images_publish_separately_and_reads_follow_current_relationship(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    assets = service(factory, tmp_path)
    first, second = [
        await assets.upload(
            actor=MANAGER,
            client_request_id=uuid4(),
            trace_id=uuid4(),
            image=RasterImage(data=raster(fmt), media_type=cast(ImageMediaType, mime)),
        )
        for fmt, mime in (("PNG", "image/png"), ("JPEG", "image/jpeg"))
    ]
    catalog = CatalogManagementService(SqlAlchemyCatalogManagementRepository(factory))
    content: Content = dict(
        name="商品图片", description="真实商品", price_minor=100, currency="CNY"
    )
    refs = (ProductImageReference(first.asset.asset_id, "正面"),)
    created = await catalog.create(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        sku="IMAGES",
        images=refs,
        **content,
    )
    product = created.product
    repo = PostgresImageAssetRepository(factory)
    with pytest.raises(AssetError):
        await repo.get_published(MANAGER.tenant_id, product.product_id, first.asset.asset_id)
    published = await catalog.publish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product.product_id,
        expected_version=product.version,
    )
    assert await assets.published_content(
        actor=MANAGER, product_id=product.product_id, asset_id=first.asset.asset_id
    )
    edited = await catalog.update(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product.product_id,
        expected_version=published.product.version,
        images=(ProductImageReference(second.asset.asset_id, "背面"),),
        **content,
    )
    storefront = SqlAlchemyStorefrontRepository(factory)
    visible = await storefront.get_product(MANAGER.tenant_id, product.product_id)
    assert visible is not None and visible.images == refs
    # Older clients omit images: preserve the draft instead of erasing it.
    saved = await catalog.update(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product.product_id,
        expected_version=edited.product.version,
        **content,
    )
    assert saved.product.images == edited.product.images
    republished = await catalog.publish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product.product_id,
        expected_version=saved.product.version,
    )
    with pytest.raises(AssetError):
        await repo.get_published(MANAGER.tenant_id, product.product_id, first.asset.asset_id)
    assert await repo.get_published(MANAGER.tenant_id, product.product_id, second.asset.asset_id)
    with pytest.raises(AssetError):
        await repo.get_published(FOREIGN.tenant_id, product.product_id, second.asset.asset_id)
    await catalog.unpublish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product.product_id,
        expected_version=republished.product.version,
    )
    with pytest.raises(AssetError):
        await repo.get_published(MANAGER.tenant_id, product.product_id, second.asset.asset_id)


async def test_foreign_and_missing_images_cannot_enter_draft(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    foreign = await service(factory, tmp_path).upload(
        actor=FOREIGN,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        image=RasterImage(data=raster(), media_type="image/png"),
    )
    catalog = CatalogManagementService(SqlAlchemyCatalogManagementRepository(factory))
    for asset_id in (foreign.asset.asset_id, uuid4()):
        with pytest.raises(CatalogManagementError) as caught:
            await catalog.create(
                actor=MANAGER,
                client_request_id=uuid4(),
                trace_id=uuid4(),
                sku=str(uuid4()),
                name="商品",
                description="说明",
                price_minor=100,
                currency="CNY",
                images=(ProductImageReference(asset_id, "商品图"),),
            )
        assert caught.value.code == "INVALID_CATALOG_INPUT"
