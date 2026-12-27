from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from tests.infrastructure.models.test_asset_raster import raster
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_production_upload_signed_identity_and_restart(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ECOMMERCE_AGENT_IMAGE_STORAGE_DIR", str(tmp_path))
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    try:
        await change_catalog_access(
            build_session_factory(engine),
            tenant_id=owner.tenant_id,
            customer_id=owner.customer_id,
            actor_subject=owner.subject,
            role="catalog_manager",
            is_active=True,
            reason="image integration test",
        )
    finally:
        await engine.dispose()
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(
        tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject=owner.subject
    )
    request_headers = {**headers, "Content-Type": "image/png", "X-Client-Request-Id": str(uuid4())}
    previous: dict[str, object] | None = None
    product_id = ""
    buyer_headers = harness.headers(
        tenant_id=owner.tenant_id,
        customer_id=owner.customer_id,
        subject="customer-without-merchant-grant",
    )
    for restart in range(2):
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="https://test",
            ) as client,
        ):
            denied = await client.post("/commerce/assets/uploads", content=raster())
            assert denied.status_code == 401
            response = await client.post(
                "/commerce/assets/uploads", content=raster(), headers=request_headers
            )
            assert response.status_code == (201 if restart == 0 else 200), response.text
            payload = response.json()
            assert payload["replayed"] == bool(restart)
            if previous is not None:
                assert payload["asset"] == previous
            previous = payload["asset"]
            content = await client.get(
                f"/commerce/assets/{payload['asset']['asset_id']}/content", headers=headers
            )
            assert content.status_code == 200
            assert content.headers["content-type"] == "image/png"
            if restart == 0:
                created = await client.post(
                    "/commerce/products",
                    headers=headers,
                    json={
                        "client_request_id": str(uuid4()),
                        "sku": "PHOTO-PRODUCT",
                        "name": "商品图",
                        "description": "发布图片流程",
                        "price_minor": 100,
                        "currency": "CNY",
                        "images": [{"asset_id": payload["asset"]["asset_id"], "alt": "正面图"}],
                    },
                )
                assert created.status_code == 201, created.text
                product = created.json()["product"]
                product_id = product["product_id"]
                unpublished = await client.get(
                    f"/storefront/products/{product_id}/images/{payload['asset']['asset_id']}",
                    headers=buyer_headers,
                )
                assert unpublished.status_code == 404
                published = await client.post(
                    f"/commerce/products/{product_id}/publish",
                    headers=headers,
                    json={
                        "client_request_id": str(uuid4()),
                        "expected_version": product["version"],
                    },
                )
                assert published.status_code == 200, published.text
            visible = await client.get(f"/storefront/products/{product_id}", headers=buyer_headers)
            assert visible.status_code == 200 and visible.json()["images"][0]["alt"] == "正面图"
            public_image = await client.get(
                f"/storefront/products/{product_id}/images/{payload['asset']['asset_id']}",
                headers=buyer_headers,
            )
            assert public_image.status_code == 200 and public_image.content == content.content
            private_image = await client.get(
                f"/commerce/assets/{payload['asset']['asset_id']}/content", headers=buyer_headers
            )
            assert private_image.status_code == 403
