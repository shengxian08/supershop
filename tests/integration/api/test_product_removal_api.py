from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.security.actor import ActorContext
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    create,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_product_delete_route_authorizes_manager_and_recovers_the_same_owned_request(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    product = (await create(service)).product
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    def headers(who: ActorContext) -> dict[str, str]:
        return harness.headers(tenant_id=who.tenant_id, customer_id=who.customer_id,
                               subject=who.subject)
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test", headers=headers(MANAGER),
    ) as client:
        path = f"/commerce/products/{product.product_id}"
        body = {"client_request_id": str(uuid4()), "expected_version": product.version}
        editor = await client.post(path + "/delete", json=body, headers=headers(EDITOR))
        foreign = await client.post(path + "/delete", json=body, headers=headers(FOREIGN))
        assert editor.status_code == 403 and foreign.status_code == 404
        forged = await client.post(path + "/delete", json={
            **body, "tenant_id": str(MANAGER.tenant_id),
        })
        assert forged.status_code == 422
        removed = await client.post(path + "/delete", json=body)
        assert removed.status_code == 200 and removed.json()["deleted"] is True
        assert removed.headers["cache-control"] == "no-store"
        replay = await client.post(path + "/delete", json=body)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        assert replay.json()["client_request_id"] == body["client_request_id"]
        assert (await client.get(path)).status_code == 404
        assert (await client.get("/commerce/products")).json()["items"] == []
        assert (await client.get(path + "/audit")).status_code == 200
    assert harness.model_inputs == []
