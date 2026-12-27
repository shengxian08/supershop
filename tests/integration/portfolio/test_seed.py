from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    ImageAssetRow,
    OrderRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.media.assets import AssetUploadResult, NormalizedUpload
from ecommerce_agent.media.contracts import RasterImage
from ecommerce_agent.portfolio.catalog_seed import PRODUCTS, verified_image
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_DRAFT_PRODUCT_ID,
    PORTFOLIO_MERCHANT,
    PORTFOLIO_ORDER_ID,
    PORTFOLIO_PAYMENT_ID,
    PORTFOLIO_TENANT_ID,
)
from ecommerce_agent.portfolio.seed import (
    PortfolioSeedError,
    ensure_base_anchors,
    seed_portfolio_demo,
)
from ecommerce_agent.security.actor import ActorContext
from tests.integration.commerce.test_image_assets import service

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_catalog_manifest_has_fifteen_products_and_fifteen_verified_local_images() -> None:
    assert len(PRODUCTS) == 15
    assert len({product.sku for product in PRODUCTS}) == 15
    assert len({product.product_id for product in PRODUCTS}) == 15
    with_images = [product for product in PRODUCTS if product.has_image]
    assert len(with_images) == 15
    assert len({product.image_request_id for product in with_images}) == 15
    assert Counter(product.category for product in PRODUCTS) == {
        "digital": 7,
        "home": 4,
        "daily": 4,
    }
    assert all(0 < product.price_minor < 200_000 for product in PRODUCTS)
    assert all(product.on_hand == 24 for product in PRODUCTS)
    assert all(product.image_alt.strip() for product in with_images)
    assert "QL-DOCK-01" not in {product.sku for product in PRODUCTS}

    for product in with_images:
        path = product.image_path
        assert path.is_file(), path
        assert path.stat().st_size <= 10_485_760
        normalized = await verified_image(product)
        assert normalized.image.media_type == "image/png"
        assert normalized.width == normalized.height == 1254
        assert product.matches_normalized(
            sha256(normalized.image.data).hexdigest(), len(normalized.image.data)
        )


async def test_catalog_manifest_rejects_changed_image_bytes(tmp_path: Path) -> None:
    product = PRODUCTS[0]
    (tmp_path / product.image_file).write_bytes(PRODUCTS[1].image_path.read_bytes())
    with pytest.raises(ValueError, match="Demo image verification failed"):
        await verified_image(product, directory=tmp_path)


async def test_seed_replays_foreign_png_encoding_and_restores_missing_blob(
    migrated_postgres_url: str,
    tmp_path: Path,
) -> None:
    """A Windows seed can resume a Linux-created request and exact blob key."""
    product = PRODUCTS[0]
    foreign_bytes = product.image_path.with_name(product.sku + "-linux.png").read_bytes()
    assert product.matches_normalized(sha256(foreign_bytes).hexdigest(), len(foreign_bytes))

    class ForeignEncodingNormalizer:
        async def normalize(self, image: RasterImage) -> NormalizedUpload:
            return NormalizedUpload(image, product.image_width, product.image_height)

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    blobs = FileBlobStore(tmp_path)
    try:
        await ensure_base_anchors(factory)
        foreign_service = ImageAssetService(
            PostgresImageAssetRepository(factory), blobs, ForeignEncodingNormalizer()
        )
        uploaded = await foreign_service.upload(
            actor=PORTFOLIO_MERCHANT,
            client_request_id=product.image_request_id,
            trace_id=product.image_request_id,
            image=RasterImage(data=foreign_bytes, media_type=product.image_media_type),
        )
        async with factory() as session:
            row = await session.get(
                ImageAssetRow, (PORTFOLIO_TENANT_ID, uploaded.asset.asset_id)
            )
            assert row is not None
            original_blob_id = row.blob_id
            blob_path = tmp_path / str(PORTFOLIO_TENANT_ID) / (str(row.blob_id) + ".blob")
        blob_path.unlink()

        await seed_portfolio_demo(
            factory, image_service=service(factory, tmp_path), blob_store=blobs
        )

        async with factory() as session:
            row = await session.get(
                ImageAssetRow, (PORTFOLIO_TENANT_ID, uploaded.asset.asset_id)
            )
            assert row is not None
            assert row.blob_id == original_blob_id
            assert row.sha256 == sha256(foreign_bytes).hexdigest()
            assert row.status == "ready"
        assert blob_path.read_bytes() == foreign_bytes
    finally:
        await engine.dispose()


async def test_portfolio_seed_is_idempotent_and_contains_full_demo_anchors(
    migrated_postgres_url: str,
    tmp_path: Path,
) -> None:
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    images = service(factory, tmp_path)
    blobs = FileBlobStore(tmp_path)
    try:
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            order = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID))
            assert order is not None and order.status == "paid"
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(InventoryRow)
                    .where(InventoryRow.tenant_id == PORTFOLIO_TENANT_ID)
                )
                == len(PRODUCTS) + 1
            )
            membership = await session.scalar(
                select(CatalogMembershipRow).where(
                    CatalogMembershipRow.tenant_id == PORTFOLIO_TENANT_ID
                )
            )
            assert membership is not None and membership.role == "catalog_manager"
            draft = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID))
            assert draft is not None and draft.is_active is False
            assert draft.specifications["product_type"] == "charger"
            assert draft.specifications["material"] and draft.specifications["dimensions"]
            assert draft.specifications["source"] == "synthetic demo specifications"

        extra_product_id = UUID("e3000000-0000-4000-8000-000000000099")
        async with factory.begin() as session:
            session.add(
                ProductRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    id=extra_product_id,
                    sku="QL-EXTRA-99",
                    name="商家新增的合成商品",
                    description="验证重复播种保留合法新增数据。",
                    price_minor=9900,
                    currency="CNY",
                    is_active=False,
                    version=1,
                    published_revision=None,
                    images=[],
                    created_at=datetime(2026, 9, 16, tzinfo=UTC),
                    updated_at=datetime(2026, 9, 16, tzinfo=UTC),
                )
            )
            await session.flush()
            session.add(
                InventoryRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    product_id=extra_product_id,
                    on_hand=3,
                    reserved=0,
                    version=0,
                )
            )
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)

        async with factory.begin() as session:
            payment = await session.get(PaymentRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PAYMENT_ID))
            assert payment is not None
            payment.provider_key = "unexpected-provider"
        try:
            with pytest.raises(PortfolioSeedError):
                await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        finally:
            async with factory.begin() as session:
                payment = await session.get(PaymentRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PAYMENT_ID))
                assert payment is not None
                payment.provider_key = "portfolio-synthetic-wechatpay"

        async with factory.begin() as session:
            payment = await session.get(PaymentRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PAYMENT_ID))
            assert payment is not None
            payment.state = "open"
        try:
            with pytest.raises(PortfolioSeedError):
                await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        finally:
            async with factory.begin() as session:
                payment = await session.get(PaymentRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PAYMENT_ID))
                assert payment is not None
                payment.state = "paid"
    finally:
        await engine.dispose()


async def test_seed_recovers_partial_import_and_missing_blob_without_touching_user_assets(
    migrated_postgres_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import uuid4

    from sqlalchemy import text

    from ecommerce_agent.infrastructure.database.models import ImageAssetRow, ProductDraftRow
    from ecommerce_agent.media.assets import AssetError
    from ecommerce_agent.media.contracts import RasterImage
    from ecommerce_agent.portfolio.fixtures import PORTFOLIO_DRAFT_PRODUCT_ID, PORTFOLIO_MERCHANT
    from tests.infrastructure.models.test_asset_raster import raster

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    images, blobs = service(factory, tmp_path), FileBlobStore(tmp_path)
    try:
        async with factory.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        original_upload = images.upload
        calls = 0

        async def interrupted_upload(
            *, actor: ActorContext, client_request_id: UUID, trace_id: UUID,
            image: RasterImage,
        ) -> AssetUploadResult:
            nonlocal calls
            calls += 1
            if calls == 4:
                raise AssetError("ASSET_STORAGE_UNAVAILABLE")
            return await original_upload(
                actor=actor, client_request_id=client_request_id, trace_id=trace_id,
                image=image,
            )

        monkeypatch.setattr(images, "upload", interrupted_upload)
        with pytest.raises(PortfolioSeedError):
            await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(ImageAssetRow)) == 3
            assert await session.scalar(select(func.count()).select_from(ProductRow)) == 2
        monkeypatch.setattr(images, "upload", original_upload)
        user_asset = await images.upload(
            actor=PORTFOLIO_MERCHANT,
            client_request_id=uuid4(),
            trace_id=uuid4(),
            image=RasterImage(data=raster(), media_type="image/png"),
        )
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            products = (await session.scalars(select(ProductRow).where(ProductRow.is_active))).all()
            assert len(products) == len(PRODUCTS)
            entries = {p.product_id: p for p in PRODUCTS}
            for product in products:
                if not entries[product.id].has_image:
                    assert product.images == []
                    continue
                assert len(product.images) == 1
                assert (
                    await images.published_content(
                        actor=PORTFOLIO_MERCHANT,
                        product_id=product.id,
                        asset_id=UUID(product.images[0]["asset_id"]),
                    )
                ).data
            draft_product = await session.get(
                ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID)
            )
            assert draft_product is not None and not draft_product.is_active
            assert draft_product.images == []
            assets = (await session.scalars(select(ImageAssetRow))).all()
            seeded = [a for a in assets if a.id != user_asset.asset.asset_id]
            before = [(a.id, a.blob_id, a.sha256) for a in seeded]
            user_row = next(a for a in assets if a.id == user_asset.asset.asset_id)
        user_path = tmp_path / str(PORTFOLIO_TENANT_ID) / (str(user_row.blob_id) + ".blob")
        user_path.unlink()
        for asset in seeded:
            (tmp_path / str(PORTFOLIO_TENANT_ID) / (str(asset.blob_id) + ".blob")).unlink()
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        assert not user_path.exists()
        async with factory.begin() as session:
            after = (
                await session.scalars(select(ImageAssetRow).where(ImageAssetRow.id != user_row.id))
            ).all()
            assert sorted(before) == sorted((a.id, a.blob_id, a.sha256) for a in after)
            for asset in after:
                assert (
                    tmp_path / str(PORTFOLIO_TENANT_ID) / (str(asset.blob_id) + ".blob")
                ).is_file()
            original = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PRODUCTS[0].product_id))
            assert original is not None
            original.price_minor, original.is_active, original.images = 555, False, []
            draft = await session.get(ProductDraftRow, (PORTFOLIO_TENANT_ID, original.id))
            assert draft is not None
            draft.description, draft.revision = "商家编辑", 7
            stock = await session.get(InventoryRow, (PORTFOLIO_TENANT_ID, original.id))
            assert stock is not None
            stock.on_hand = 5
            order = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID))
            assert order is not None
            order.status = "shipped"
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            original = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PRODUCTS[0].product_id))
            assert original is not None
            assert (original.price_minor, original.is_active, original.images) == (555, False, [])
            draft = await session.get(ProductDraftRow, (PORTFOLIO_TENANT_ID, original.id))
            assert draft is not None
            assert (draft.description, draft.revision) == ("商家编辑", 7)
            stock = await session.get(InventoryRow, (PORTFOLIO_TENANT_ID, original.id))
            assert stock is not None
            assert stock.on_hand == 5
            order = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID))
            assert order is not None
            assert order.status == "shipped"
        async with factory.begin() as session:
            tampered_asset = await session.get(ImageAssetRow, (PORTFOLIO_TENANT_ID, seeded[0].id))
            assert tampered_asset is not None
            tampered_asset.sha256 = "0" * 64
        (tmp_path / str(PORTFOLIO_TENANT_ID) / (str(seeded[0].blob_id) + ".blob")).unlink()
        with pytest.raises(PortfolioSeedError):
            await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        assert not (
            tmp_path / str(PORTFOLIO_TENANT_ID) / (str(seeded[0].blob_id) + ".blob")
        ).exists()
    finally:
        await engine.dispose()


async def test_seed_sku_collision_rolls_back_entire_catalog_batch(
    migrated_postgres_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import uuid4

    from sqlalchemy import text

    from ecommerce_agent.media.assets import AssetError

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    images, blobs = service(factory, tmp_path), FileBlobStore(tmp_path)
    try:
        async with factory.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        original_upload = images.upload

        async def interrupted_upload(
            *, actor: ActorContext, client_request_id: UUID, trace_id: UUID,
            image: RasterImage,
        ) -> AssetUploadResult:
            raise AssetError("ASSET_STORAGE_UNAVAILABLE")

        monkeypatch.setattr(images, "upload", interrupted_upload)
        with pytest.raises(PortfolioSeedError):
            await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        collision_id = uuid4()
        async with factory.begin() as session:
            session.add(
                ProductRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    id=collision_id,
                    sku=PRODUCTS[-1].sku,
                    name="Existing merchant product",
                    description="Preserve",
                    price_minor=123,
                    currency="CNY",
                    is_active=False,
                    version=3,
                    images=[],
                )
            )
        monkeypatch.setattr(images, "upload", original_upload)
        with pytest.raises(PortfolioSeedError, match="SKU"):
            await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(ProductRow)) == 3
            collision = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, collision_id))
            assert collision is not None
            assert (collision.name, collision.price_minor, collision.version) == (
                "Existing merchant product",
                123,
                3,
            )
    finally:
        await engine.dispose()


async def test_existing_edited_original_is_not_enriched_and_missing_products_are_added(
    migrated_postgres_url: str,
    tmp_path: Path,
) -> None:
    from sqlalchemy import text

    from ecommerce_agent.infrastructure.database.models import ProductDraftRow
    from ecommerce_agent.portfolio.seed import ensure_base_anchors

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        await ensure_base_anchors(factory)
        async with factory.begin() as session:
            original = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PRODUCTS[0].product_id))
            assert original is not None
            draft = await session.get(ProductDraftRow, (PORTFOLIO_TENANT_ID, original.id))
            assert draft is not None
            draft.description, draft.revision = "Edited unpublished draft", 2
        await seed_portfolio_demo(
            factory, image_service=service(factory, tmp_path), blob_store=FileBlobStore(tmp_path)
        )
        async with factory() as session:
            original = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PRODUCTS[0].product_id))
            assert original is not None
            assert original.images == []
            assert (
                original.description == "用于演示 Agent 查询、购物车提案和受控写入的稳定合成商品。"
            )
            draft = await session.get(ProductDraftRow, (PORTFOLIO_TENANT_ID, original.id))
            assert draft is not None
            assert (draft.description, draft.revision, draft.images) == (
                "Edited unpublished draft",
                2,
                [],
            )
            assert (
                await session.scalar(select(func.count()).select_from(ProductRow))
                == len(PRODUCTS) + 1
            )
    finally:
        await engine.dispose()


async def test_seed_backfills_unknown_specs_and_preserves_existing_customer_activity(
    migrated_postgres_url: str, tmp_path: Path,
) -> None:
    from sqlalchemy import text

    from ecommerce_agent.infrastructure.database.models import CustomerRow
    from ecommerce_agent.infrastructure.database.purchasing_models import PurchaseCartRow
    from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER, PORTFOLIO_CUSTOMER_ID

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    images, blobs = service(factory, tmp_path), FileBlobStore(tmp_path)
    try:
        async with factory.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory.begin() as session:
            # Simulate existing catalog rows that received the empty migration default.
            for entry in PRODUCTS:
                row = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, entry.product_id))
                assert row is not None
                row.specifications = {}
            stock = await session.get(InventoryRow, (PORTFOLIO_TENANT_ID, PRODUCTS[-1].product_id))
            assert stock is not None
            stock.on_hand, stock.reserved, stock.version = 9, 2, 7
            order = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID))
            assert order is not None
            order.status = "shipped"
            cart = await session.get(PurchaseCartRow, (
                PORTFOLIO_TENANT_ID, PORTFOLIO_CUSTOMER_ID, PORTFOLIO_CUSTOMER.subject,
            ))
            assert cart is not None
            cart.version = 4
            customer = await session.get(CustomerRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_CUSTOMER_ID))
            assert customer is not None
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            for entry in PRODUCTS:
                row = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, entry.product_id))
                assert row is not None
                assert row.specifications == entry.specifications.model_dump(
                    mode="json", exclude_defaults=True,
                )
            stock = await session.get(InventoryRow, (PORTFOLIO_TENANT_ID, PRODUCTS[-1].product_id))
            assert stock is not None and (stock.on_hand, stock.reserved, stock.version) == (9, 2, 7)
            order = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID))
            assert order is not None and order.status == "shipped"
            cart = await session.get(PurchaseCartRow, (
                PORTFOLIO_TENANT_ID, PORTFOLIO_CUSTOMER_ID, PORTFOLIO_CUSTOMER.subject,
            ))
            assert cart is not None and cart.version == 4
            assert await session.scalar(select(func.count()).select_from(ImageAssetRow)) == 15
            assert await session.scalar(select(func.count()).select_from(ProductRow)) == 16
    finally:
        await engine.dispose()


async def test_seed_backfills_only_untouched_sample_photos(
    migrated_postgres_url: str, tmp_path: Path,
) -> None:
    from sqlalchemy import text

    from ecommerce_agent.infrastructure.database.models import ProductDraftRow

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    images, blobs = service(factory, tmp_path), FileBlobStore(tmp_path)
    samples = PRODUCTS[-3:]
    try:
        async with factory.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory.begin() as session:
            for entry in samples:
                row = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, entry.product_id))
                draft = await session.get(ProductDraftRow, (PORTFOLIO_TENANT_ID, entry.product_id))
                assert row is not None and draft is not None
                row.images = draft.images = []
                if entry == samples[1]:
                    row.price_minor = 777
                if entry == samples[2]:
                    draft.name = "Merchant edited draft"
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            for index, entry in enumerate(samples):
                row = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, entry.product_id))
                draft = await session.get(ProductDraftRow, (PORTFOLIO_TENANT_ID, entry.product_id))
                assert row is not None and draft is not None
                assert bool(row.images) is (index == 0)
                assert row.images == draft.images
                if index == 1:
                    assert row.price_minor == 777
                if index == 2:
                    assert draft.name == "Merchant edited draft"
    finally:
        await engine.dispose()


async def test_seed_preserves_nonempty_published_specs_on_rerun(
    migrated_postgres_url: str, tmp_path: Path,
) -> None:
    from sqlalchemy import text

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    images, blobs = service(factory, tmp_path), FileBlobStore(tmp_path)
    replacement = {"weight_g": 230, "source": "synthetic edited demo specifications"}
    try:
        async with factory.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory.begin() as session:
            row = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PRODUCTS[-1].product_id))
            assert row is not None
            row.specifications = replacement
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        async with factory() as session:
            row = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PRODUCTS[-1].product_id))
            assert row is not None and row.specifications == replacement
    finally:
        await engine.dispose()
