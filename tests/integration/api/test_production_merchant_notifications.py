import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_notification_http_authentication_privacy_read_and_tenant_boundary(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, order, _ = await paid_order(factory, service)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    path = "/commerce/merchant/notifications"
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="https://test",
        ) as client,
    ):
        assert (await client.get(path)).status_code == 401
        notice = None
        for actor, expected in [(MANAGER, 200), (EDITOR, 403), (FOREIGN, 200)]:
            headers = harness.headers(
                tenant_id=actor.tenant_id, customer_id=actor.customer_id, subject=actor.subject
            )
            result = await client.get(path, headers=headers)
            assert result.status_code == expected, result.text
            assert result.headers["cache-control"] == "no-store"
            assert "shipping" not in result.text and "phone" not in result.text
            if actor == MANAGER:
                notice = result.json()["items"][0]
                assert notice["order"]["order_id"] == str(order.order_id)
                assert result.json()["pending_dispatch_count"] == 1
            if actor == FOREIGN:
                assert result.json()["items"] == []
        assert notice is not None
        read_path = f"{path}/{notice['notification_id']}/read"
        foreign_headers = harness.headers(
            tenant_id=FOREIGN.tenant_id, customer_id=FOREIGN.customer_id, subject=FOREIGN.subject
        )
        assert (await client.post(read_path, headers=foreign_headers)).status_code == 404
        manager_headers = harness.headers(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject=MANAGER.subject
        )
        first = await client.post(read_path, headers=manager_headers)
        replay = await client.post(read_path, headers=manager_headers)
        assert first.status_code == replay.status_code == 200
        assert first.json()["read_at"] == replay.json()["read_at"]
        assert (await client.get(path, headers=manager_headers)).json()["unread_count"] == 0
        assert (await client.get(path, headers=manager_headers)).json()[
            "pending_dispatch_count"
        ] == 1
        assert (
            await client.get(
                path, params={"cursor": f"0:{order.order_id}"}, headers=foreign_headers
            )
        ).status_code == 404
        assert (
            await client.get(
                path, params={"cursor": f"9:{order.order_id}"}, headers=manager_headers
            )
        ).status_code == 422
        orders_path = "/commerce/merchant/orders"
        assert (
            await client.get(
                orders_path, params={"cursor": f"0:{order.order_id}"}, headers=manager_headers
            )
        ).status_code == 200
        assert (
            await client.get(
                orders_path, params={"cursor": f"0:{order.order_id}"}, headers=foreign_headers
            )
        ).status_code == 404
        assert (
            await client.get(
                orders_path, params={"cursor": f"9:{order.order_id}"}, headers=manager_headers
            )
        ).status_code == 422
