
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


async def test_customer_hide_route_is_removed_and_legacy_read_remains_available(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    purchases, _, order, _ = await prepared(factory, service)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    headers = harness.headers(tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id,
                              subject=MANAGER.subject)
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test", headers=headers,
    ) as client:
        path = f"/commerce/orders/{order.order_id}"
        visible = await client.get(path + "/visibility")
        assert visible.status_code == 200 and not visible.json()["hidden_from_customer"]
        assert visible.json()["status"] == "pending_payment"
        spoof = await client.post(path + "/hide", json={"customer_id": str(MANAGER.customer_id)})
        assert spoof.status_code == 404
        foreign = await client.post(path + "/hide", json={}, headers=harness.headers(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject="other",
        ))
        assert foreign.status_code == 404
        foreign_read = await client.get(path + "/visibility", headers=harness.headers(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject="other",
        ))
        assert foreign_read.status_code == 404
        blocked = await client.post(path + "/hide", json={})
        assert blocked.status_code == 404
        assert (await client.get(path + "/visibility")).json()["hidden_from_customer"] is False
        await purchases.cancel(scope(MANAGER), order.order_id, uuid4())
        assert (await client.post(path + "/hide", json={})).status_code == 404
        # A historical visibility record can still be read without restoring or erasing it.
        await purchases.hide_order(scope(MANAGER), order.order_id)
        hidden = (await client.get(path)).json()
        assert hidden["hidden_from_customer"] and hidden["status"] == "cancelled"
        assert (await client.get(path + "/visibility")).json() == hidden
        assert (await client.get("/commerce/orders")).json()["items"] == []
    assert harness.model_inputs == []
