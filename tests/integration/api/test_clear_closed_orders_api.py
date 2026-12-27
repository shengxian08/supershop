from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import scope
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.commerce.test_payments import prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_clear_closed_route_is_removed_and_history_is_preserved(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _, order, _ = await prepared(factory, service)
    await repo.cancel(scope(MANAGER), order.order_id, uuid4())
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id,
                              subject=MANAGER.subject)
    app = harness.app()
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test", headers=headers,
    ) as client:
        summary = await client.get("/commerce/orders/closed-summary")
        assert summary.status_code == 200
        assert summary.headers["cache-control"] == "no-store"
        preview = summary.json()
        assert preview["eligible_count"] == 1
        assert len((await client.get("/commerce/orders")).json()["items"]) == 1
        path = "/commerce/orders/clear-closed"
        forged = {**preview, "customer_id": str(MANAGER.customer_id)}
        assert (await client.post(path, json=forged)).status_code in {404, 405}
        bad_count = await client.post(path, json={**preview, "eligible_count": True})
        assert bad_count.status_code in {404, 405}
        other = await client.post(path, json=preview, headers=harness.headers(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject="other",
        ))
        assert other.status_code in {404, 405}
        cleared = await client.post(path, json=preview)
        assert cleared.status_code in {404, 405}
        assert (await client.post(path, json=preview)).status_code in {404, 405}
        assert (await client.get("/commerce/orders/closed-summary")).json()["eligible_count"] == 1
        assert len((await client.get("/commerce/orders")).json()["items"]) == 1
        direct = await client.get(f"/commerce/orders/{order.order_id}")
        assert direct.json()["hidden_from_customer"] is False
    assert harness.model_inputs == []
