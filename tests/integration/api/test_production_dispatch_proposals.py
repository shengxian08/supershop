import json
from io import StringIO
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.fulfillment_models import FulfillmentActionRow
from ecommerce_agent.infrastructure.database.models import ShipmentRow
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    answer_response,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_purchasing import address
from tests.integration.modules.catalog.test_catalog_management import (
    MANAGER,
    factory,
    service,
)
from tests.unit.test_proposal_contracts import assert_strict_objects

__all__ = ["factory", "production_logs", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def call(name: str, arguments: object, index: int) -> dict[str, object]:
    return {
        "object": "response",
        "status": "completed",
        "output": [
            {
                "type": "function_call",
                "id": f"fc_{index}",
                "call_id": f"call_{index}",
                "name": name,
                "status": "completed",
                "arguments": json.dumps(arguments),
            }
        ],
    }


async def test_verified_agent_proposes_then_explicit_http_dispatch_survives_restart(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
) -> None:
    purchases, order, product_id = await paid_order(factory, service)
    before = await purchases.inventory(scope(MANAGER), product_id)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    input = DispatchProposalInput(order_id=order.order_id, carrier="顺丰", tracking_number="SF123")
    harness.responses.extend(
        [
            call("list_managed_orders", {"cursor": None}, 1),
            call("propose_order_dispatch", input.model_dump(mode="json"), 2),
            answer_response("已准备发货提案。请在待确认操作中核对订单和运单。"),
        ]
    )
    headers = harness.headers(
        tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject=MANAGER.subject
    )
    chat_body = {
        "client_request_id": str(uuid4()),
        "message": "为已支付订单准备发货提案。承运商顺丰。运单号 SF123",
    }
    app = harness.app()
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="https://test",
            headers=headers,
        ) as client,
    ):
        response = await client.post("/agent/chat", json=chat_body)
        assert response.status_code == 200, response.text
        tools = harness.model_inputs[0]["tools"]
        assert isinstance(tools, list)
        for tool in tools:
            assert_strict_objects(tool["parameters"])
        names = {tool["name"] for tool in tools}
        assert {"list_managed_orders", "propose_order_dispatch"} <= names
        assert not any("confirm" in name or name == "dispatch_order" for name in names)
        pending = await client.get("/commerce/dispatch-proposals")
        assert pending.status_code == 200 and pending.headers["cache-control"] == "no-store"
        items = pending.json()["items"]
        assert len(items) == 1 and items[0]["status"] == "pending"
        proposal = items[0]
        assert proposal["order"]["order_id"] == str(order.order_id)
        assert (await client.get(f"/commerce/orders/{order.order_id}/fulfillment")).json()[
            "shipment"
        ] is None
        path = "/commerce/dispatch-proposals/" + proposal["proposal_id"]
        links = await client.get(f"/commerce/agent-runs/{response.json()['run_id']}/proposals")
        assert links.status_code == 200, links.text
        assert links.json()["items"][0]["kind"] == "dispatch"
        assert links.json()["items"][0]["proposal_id"] == path.rsplit("/", 1)[1]

        assert (await client.post(path + "/confirm", json={"digest": "0" * 64})).status_code == 409
        assert (
            await client.post(
                path + "/confirm",
                json={
                    "digest": proposal["digest"],
                    "carrier": "篡改",
                },
            )
        ).status_code == 422
        assert (
            await client.get(
                path,
                headers=harness.headers(
                    tenant_id=MANAGER.tenant_id,
                    customer_id=MANAGER.customer_id,
                    subject="other",
                ),
            )
        ).status_code == 403
        assert (
            await client.post(
                "/commerce/dispatch-proposals",
                content=b"x" * 32769,
                headers={"Content-Type": "application/json"},
            )
        ).status_code == 413
        confirmed = await client.post(path + "/confirm", json={"digest": proposal["digest"]})
        assert confirmed.status_code == 200, confirmed.text
        result = confirmed.json()
        assert result["status"] == "applied"
        assert result["result"]["shipment"]["tracking_number"] == "SF123"
        assert result["result"]["shipment"]["source"] == "merchant_recorded"
        assert (await client.get(f"/commerce/orders/{order.order_id}")).json()[
            "status"
        ] == "shipped"
    restarted = harness.app()
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="https://test",
            headers=headers,
        ) as client,
    ):
        assert (await client.get(path)).json() == result
        assert (
            await client.post(path + "/confirm", json={"digest": proposal["digest"]})
        ).json() == result
        replay = (await client.post("/agent/chat", json=chat_body)).json()
        assert replay["replayed"] is True
        assert {k: v for k, v in replay.items() if k not in {"trace_id", "replayed"}} == {
            k: v for k, v in response.json().items() if k not in {"trace_id", "replayed"}
        }
    assert len(harness.model_inputs) == 3
    assert await purchases.inventory(scope(MANAGER), product_id) == before
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 1
        assert await session.scalar(select(func.count()).select_from(FulfillmentActionRow)) == 1
    model_text = json.dumps(harness.model_inputs, ensure_ascii=False)
    logs = production_logs.getvalue()
    for private in [
        address().recipient,
        address().phone,
        address().address_line,
        proposal["digest"],
    ]:
        assert private not in model_text and private not in logs
    assert "requires_explicit_confirmation" in model_text
    assert "SF123" not in logs
