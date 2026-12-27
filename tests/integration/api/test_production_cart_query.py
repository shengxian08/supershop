import json
from io import StringIO
from typing import cast
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import CartChange, scope
from ecommerce_agent.infrastructure.database.models import OrderRow, ProductRow
from ecommerce_agent.infrastructure.database.purchasing_models import PurchaseCartRow
from ecommerce_agent.security.actor import ActorContext
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    answer_response,
    app_lifespan,
    install_remote_stubs,
    production_logs,  # noqa: F401 -- expose the shared fixture in this module
)
from tests.integration.commerce.test_purchasing import stocked
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def call(arguments: dict[str, object] | None = None) -> dict[str, object]:
    return {"object": "response", "status": "completed", "output": [{
        "type": "function_call", "id": "fc_cart", "call_id": "private_cart_call",
        "name": "get_cart", "status": "completed",
        "arguments": json.dumps(arguments or {"offset": 0, "limit": 10}),
    }]}


async def test_production_customer_cart_history_replay_and_identity_isolation(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> None:
    log_output = cast(StringIO, request.getfixturevalue("production_logs"))
    repo, product = await stocked(factory, service)
    customer = ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "cart-customer")
    cart = await repo.change_cart(scope(customer), CartChange(
        client_request_id=uuid4(), expected_version=0, product_id=product, quantity=2,
    ), uuid4())
    stock_before = await repo.inventory(scope(MANAGER), product)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(tenant_id=customer.tenant_id, customer_id=customer.customer_id,
                              subject=customer.subject)
    payload = {"client_request_id": str(uuid4()), "message": "PRIVATE_CART_PROMPT 查询购物车"}
    harness.responses.extend([call(), answer_response("购物车当前估算合计2元。")])
    app = harness.app()
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test", headers=headers,
    ) as client:
        assert (await client.get("/commerce/access")).json() == {"role": None}
        response = await client.post("/agent/chat", json=payload)
        assert response.status_code == 200, response.text
        result = response.json()
        snapshot = result["presentation"]
        assert snapshot["blocks"][0]["kind"] == "cart"
        data = snapshot["blocks"][0]["data"]
        assert data["items"] == [
            item.model_dump(mode="json", exclude={"images"} if not item.images else set())
            for item in cart.items
        ]
        assert data["total_amount_minor"] == 200 and data["cart_version"] == 1
        assert "quote_digest" not in response.text
        step_path = f"/commerce/agent-runs/{result['run_id']}/steps"
        steps = await client.get(step_path)
        assert steps.status_code == 200, steps.text
        assert steps.json()["access_role"] is None
        step = steps.json()["items"][1]
        assert step["tool_name"] == "get_cart"
        assert step["display"]["presentation"]["blocks"] == [
            block for block in snapshot["blocks"] if block["kind"] == "cart"
        ]
        assert any(block["kind"] == "agent_task" for block in snapshot["blocks"])
        assert "private_cart_call" not in steps.text
        history_path = f"/agent/sessions/{result['session_id']}/turns"
        assert (await client.get(history_path)).json()["turns"][0]["presentation"] == snapshot
        tools = harness.model_inputs[0]["tools"]
        assert isinstance(tools, list) and any(t["name"] == "get_cart" for t in tools)
        assert "quote_digest" not in json.dumps(harness.model_inputs)
        for other in (
            MANAGER,
            ActorContext(EDITOR.tenant_id, EDITOR.customer_id, customer.subject),
            ActorContext(FOREIGN.tenant_id, customer.customer_id, customer.subject),
        ):
            foreign = harness.headers(tenant_id=other.tenant_id, customer_id=other.customer_id,
                                      subject=other.subject)
            assert (await client.get(history_path, headers=foreign)).status_code == 404
            assert (await client.get(step_path, headers=foreign)).status_code == 404
            harness.responses.extend([call(), answer_response("购物车为空。")])
            empty = await client.post("/agent/chat", headers=foreign,
                                      json={"client_request_id": str(uuid4()), "message": "我的车"})
            assert empty.status_code == 200, empty.text
            assert empty.json()["presentation"]["blocks"][0]["data"]["items"] == []
        # Reading an empty cart must not create its header; no business writes from the tool.
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(PurchaseCartRow)) == 1
            assert await session.scalar(select(func.count()).select_from(OrderRow)) == 0
        assert (await repo.cart(scope(customer))) == cart
        assert (await repo.inventory(scope(MANAGER), product)) == stock_before
    async with factory.begin() as session:
        await session.execute(update(ProductRow).where(ProductRow.id == product).values(
            price_minor=399, name="PRIVATE_NEW_CART_PRODUCT",
        ))
    await repo.change_cart(scope(customer), CartChange(
        client_request_id=uuid4(), expected_version=1, product_id=product, quantity=3,
    ), uuid4())
    restarted = harness.app()
    async with app_lifespan(restarted), httpx.AsyncClient(
        transport=httpx.ASGITransport(restarted), base_url="https://test", headers=headers,
    ) as client:
        calls_before = len(harness.model_inputs)
        replay = await client.post("/agent/chat", json=payload)
        assert replay.status_code == 200 and replay.json()["replayed"]
        assert replay.json()["presentation"] == snapshot
        assert (await client.get(history_path)).json()["turns"][0]["presentation"] == snapshot
        assert len(harness.model_inputs) == calls_before
        harness.responses.extend([call(), answer_response("当前估算11.97元。")])
        fresh = await client.post("/agent/chat", json={
            "client_request_id": str(uuid4()), "session_id": result["session_id"],
            "message": "重新读取我的车",
        })
        assert fresh.status_code == 200, fresh.text
        current = fresh.json()["presentation"]["blocks"][0]["data"]
        assert current["total_amount_minor"] == 1197 and current["cart_version"] == 2
        # Saved cards are not added as model context: the fresh tool alone returns the new price.
        before_tool = json.dumps(harness.model_inputs[-2]["input"])
        assert '"cart_version"' not in before_tool and '"unit_price_minor"' not in before_tool
    logs = log_output.getvalue()
    assert logs and all(sentinel not in logs for sentinel in (
        "PRIVATE_CART_PROMPT", "PRIVATE_NEW_CART_PRODUCT", "private_cart_call", cart.quote_digest,
    ))
