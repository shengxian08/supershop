"""JWT/HTTP/PG cancellation, strict request shape, and payment facts."""

from dataclasses import replace
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.api.dependencies import get_aftersales_service
from ecommerce_agent.commerce.aftersales import RefundProvider
from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_payments import PROVIDER, prepared
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("paid", [False, True])
async def test_cancel_before_dispatch_http_contract(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch, paid: bool,
) -> None:
    if paid:
        purchases, order, _ = await paid_order(factory, service)
    else:
        purchases, _, order, _ = await prepared(factory, service)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    provider = AsyncMock(spec=RefundProvider)
    provider.key = PROVIDER
    aftersales = AfterSaleService(
        PostgresAfterSaleRepository(factory), cast(RefundProvider, provider)
    )
    app.dependency_overrides[get_aftersales_service] = lambda: aftersales
    headers = harness.headers(tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id,
                              subject=MANAGER.subject)
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test", headers=headers,
    ) as client:
        path = f"/commerce/orders/{order.order_id}/cancel-before-dispatch"
        body = {"client_request_id": str(uuid4())}
        assert (await client.post(path, json={})).status_code == 422
        spoof = await client.post(path, json={**body, "customer_id": str(uuid4())})
        assert spoof.status_code == 422
        assert (await client.post(path, json={"client_request_id": "invalid"})).status_code == 422
        for actor in (EDITOR, FOREIGN, replace(MANAGER, subject="different")):
            other = await client.post(path, json=body, headers=harness.headers(
                tenant_id=actor.tenant_id, customer_id=actor.customer_id, subject=actor.subject,
            ))
            assert other.status_code == 404
        result = await client.post(path, json=body)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        data = result.json()
        assert data["cancellation_requested"] is True
        assert data["status"] == ("refund_pending" if paid else "cancelled")
        assert data["cancelled_reason"] == (None if paid else "user")
        if paid:
            assert data["aftersale"]["cancelled_before_dispatch"] is True
            detail = await client.get(f'/commerce/aftersales/{data["aftersale"]["case_id"]}')
            assert detail.json()["case"]["cancelled_before_dispatch"] is True
            assert any(e["action"] == "approve" and e["actor_role"] == "system"
                       for e in detail.json()["events"])
        assert (await client.post(path, json=body)).json() == data
        stored = await purchases.order(scope(MANAGER), order.order_id)
        assert stored.model_dump(mode="json") == data
        schema = (await client.get("/openapi.json")).json()
        assert "/commerce/orders/{order_id}/hide" not in schema["paths"]
        assert "/commerce/orders/clear-closed" not in schema["paths"]
    provider.query.assert_not_awaited()
    provider.submit.assert_not_awaited()
    assert harness.model_inputs == []
