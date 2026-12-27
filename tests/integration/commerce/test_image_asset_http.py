from pathlib import Path
from typing import cast
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from tests.api.test_app import AlwaysReadyProbe
from tests.infrastructure.models.test_asset_raster import raster
from tests.integration.commerce.test_image_assets import service
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_http_binary_upload_and_private_image_response(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    app = create_http_app(app_name="Image HTTP", production_safe=True)
    install_api_dependencies(
        app,
        ApiDependencies(
            agent_chat_service=cast(AgentChatService, object()),
            actor_resolver=StaticActorResolver(MANAGER),
            readiness_probe=AlwaysReadyProbe(),
            image_asset_service=service(factory, tmp_path),
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test"
    ) as client:
        headers = {"Content-Type": "image/png", "X-Client-Request-Id": str(uuid4())}
        response = await client.post("/commerce/assets/uploads", content=raster(), headers=headers)
        assert response.status_code == 201, response.text
        payload = response.json()
        assert set(payload) == {"asset", "client_request_id", "replayed"}
        assert not {
            "blob_id",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "lease_expires_at",
        } & set(payload["asset"])
        assert "PRIVATE_DESCRIPTION" not in response.text and str(tmp_path) not in response.text
        asset = payload["asset"]
        path = "/commerce/assets/" + asset["asset_id"]
        assert (await client.get(path)).json() == asset
        image = await client.get(path + "/content")
        assert image.headers["content-type"] == "image/png"
        assert image.headers["x-content-type-options"] == "nosniff"
        assert image.headers["cross-origin-resource-policy"] == "same-origin"
        assert image.headers["cache-control"] == "no-store"
        assert b"PRIVATE_DESCRIPTION" not in image.content
        repeated = await client.post("/commerce/assets/uploads", content=raster(), headers=headers)
        assert repeated.status_code == 200 and repeated.json()["replayed"]
        invalid = await client.post("/commerce/assets/uploads", content=b"<svg/>", headers=headers)
        assert invalid.status_code == 409
        invalid = await client.post(
            "/commerce/assets/uploads",
            content=b"<svg/>",
            headers={**headers, "X-Client-Request-Id": str(uuid4())},
        )
        assert invalid.status_code == 422 and invalid.headers["cache-control"] == "no-store"
        large = await client.post(
            "/commerce/assets/uploads", content=b"x" * (10_485_760 + 1), headers=headers
        )
        assert large.status_code == 413


async def test_portfolio_app_serves_all_seeded_images_without_external_generation(
    migrated_postgres_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hashlib import sha256

    from pydantic import SecretStr
    from sqlalchemy import func, select, text

    from ecommerce_agent.core.settings import AppEnvironment, Settings
    from ecommerce_agent.infrastructure.database.models import ImageAssetRow, ProductRow
    from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
    from ecommerce_agent.infrastructure.media.files import FileBlobStore
    from ecommerce_agent.portfolio.app import create_portfolio_demo_app
    from ecommerce_agent.portfolio.catalog_seed import PRODUCTS, verified_image
    from ecommerce_agent.portfolio.seed import seed_portfolio_demo

    static = tmp_path / "web"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>Demo</title>")
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setenv("APP_ENV", "portfolio-demo")
    settings = Settings(
        environment=AppEnvironment.DEMO,
        database_url=SecretStr(migrated_postgres_url),
        demo_provider="deterministic",
        portfolio_demo_origin="http://127.0.0.1:8002",
        portfolio_demo_session_key=SecretStr("a" * 64),
        demo_static_dir=str(static),
        image_storage_dir=str(private),
    )
    app = create_portfolio_demo_app(settings=settings)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions.begin() as session:
            await session.execute(text("TRUNCATE tenants CASCADE"))
        await seed_portfolio_demo(
            sessions, image_service=service(sessions, private), blob_store=FileBlobStore(private)
        )
        async with sessions() as session:
            products = (await session.scalars(select(ProductRow).where(ProductRow.is_active))).all()
            assets = (await session.scalars(select(ImageAssetRow))).all()
        assert len(products) == 15
        assert {product.id for product in products} == {entry.product_id for entry in PRODUCTS}
        with_images = [product for product in products if product.images]
        without_images = [product for product in products if not product.images]
        expected_images = sum(product.has_image for product in PRODUCTS)
        assert len(with_images) == len(assets) == expected_images
        assert len(without_images) == len(PRODUCTS) - expected_images
        assert all(asset.source == "upload" and asset.status == "ready" for asset in assets)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:8002"
            ) as client,
        ):
            login = await client.post(
                "/demo/login/customer",
                data={"username": "linxiao", "password": "demo2026"},
                headers={
                    "origin": "http://127.0.0.1:8002",
                    "sec-fetch-site": "same-origin",
                    "sec-fetch-mode": "navigate",
                    "sec-fetch-dest": "document",
                    "sec-fetch-user": "?1",
                },
            )
            assert login.status_code == 303
            meta = (await client.get("/demo/meta")).json()
            assert meta["images"] == "local-assets-only"
            for product in with_images:
                assert len(product.images) == 1
                ref = product.images[0]
                response = await client.get(
                    f"/storefront/products/{product.id}/images/{ref['asset_id']}"
                )
                assert response.status_code == 200, response.text[:200]
                assert response.headers["content-type"] == "image/png"
                expected = next(p for p in PRODUCTS if p.product_id == product.id)
                assert expected.has_image and ref["alt"] == expected.image_alt
                assert (
                    sha256(response.content).hexdigest()
                    == sha256((await verified_image(expected)).image.data).hexdigest()
                )
                assert expected.matches_normalized(
                    sha256(response.content).hexdigest(),
                    len(response.content),
                )
                assert response.headers["x-content-type-options"] == "nosniff"
            for product in without_images:
                expected = next(p for p in PRODUCTS if p.product_id == product.id)
                assert not expected.has_image and product.images == []
                assert product.specifications == expected.specifications.model_dump(
                    mode="json",
                    exclude_defaults=True,
                )
                response = await client.get(f"/storefront/products/{product.id}")
                assert response.status_code == 200, response.text[:200]
                public = response.json()
                assert public["images"] == []
                assert public["specifications"] == expected.specifications.model_dump(mode="json")
                assert public["specifications"]["source"] == "synthetic demo specifications"
                assert public["specifications"]["product_type"] == "headphones"
                missing_image = await client.get(
                    f"/storefront/products/{product.id}/images/{uuid4()}",
                )
                assert missing_image.status_code == 404
            async with sessions() as session:
                assert (
                    await session.scalar(select(func.count()).select_from(ImageAssetRow))
                    == expected_images
                )
    finally:
        await engine.dispose()
