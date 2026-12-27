"""Real JWT/HTTP/PostgreSQL checkout, with only remote JWKS/model stubs."""

import json
from uuid import uuid4

import httpx
import pytest

from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    answer_response,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.commerce.test_purchasing import address
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_purchasing_http_restart_agent_snapshot_and_private_errors(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    outsider = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(
        tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject=owner.subject
    )
    foreign = harness.headers(
        tenant_id=outsider.tenant_id, customer_id=outsider.customer_id, subject=outsider.subject
    )
    try:
        await change_catalog_access(
            factory,
            tenant_id=owner.tenant_id,
            customer_id=owner.customer_id,
            actor_subject=owner.subject,
            role="catalog_manager",
            is_active=True,
            reason="purchasing HTTP fixture",
        )
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://test",
                headers=headers,
            ) as client,
        ):
            created = await client.post(
                "/commerce/products",
                json={
                    "client_request_id": str(uuid4()),
                    "sku": "CHECKOUT-HTTP",
                    "name": "真实购买商品",
                    "description": "购买测试",
                    "price_minor": 12900,
                    "currency": "CNY",
                },
            )
            assert created.status_code == 201, created.text
            product_id = created.json()["product"]["product_id"]
            product_path = f"/commerce/products/{product_id}"
            assert (
                await client.post(
                    product_path + "/publish",
                    json={
                        "client_request_id": str(uuid4()),
                        "expected_version": 1,
                    },
                )
            ).status_code == 200
            stock_path = f"/commerce/inventory/{product_id}"
            adjusted = await client.post(
                stock_path + "/adjust",
                json={
                    "client_request_id": str(uuid4()),
                    "expected_version": 0,
                    "delta": 5,
                    "reason": "PRIVATE-STOCK-REASON",
                },
            )
            assert adjusted.status_code == 200, adjusted.text
            assert adjusted.json()["available"] == 5
            cart_response = await client.post(
                "/commerce/cart/items",
                json={
                    "client_request_id": str(uuid4()),
                    "expected_version": 0,
                    "product_id": product_id,
                    "quantity": 2,
                },
            )
            assert cart_response.status_code == 200, cart_response.text
            cart = cart_response.json()
            body = {
                "client_request_id": str(uuid4()),
                "cart_version": cart["version"],
                "quote_digest": cart["quote_digest"],
                "shipping": address().model_dump(),
            }
            invalid = await client.post(
                "/commerce/checkout",
                json={
                    **body,
                    "tenant_id": str(outsider.tenant_id),
                    "shipping": {**body["shipping"], "recipient": "PRIVATE-INVALID\u0000RECIPIENT"},
                },
            )
            assert invalid.status_code == 422
            assert "PRIVATE-INVALID" not in invalid.text and "测试地址" not in invalid.text
            oversized = await client.post(
                "/commerce/checkout",
                content="x" * 32769,
                headers={"Content-Type": "application/json"},
            )
            assert oversized.status_code == 413
            result = await client.post("/commerce/checkout", json=body)
            assert result.status_code == 200, result.text
            assert result.headers["cache-control"] == "no-store"
            order = result.json()
            assert order["status"] == "pending_payment" and order["total_amount_minor"] == 25800
            assert order["items"][0]["unit_price_minor"] == 12900
            order_path = "/commerce/orders/" + order["order_id"]
            assert (await client.get(order_path, headers=foreign)).status_code == 404
            assert (await client.get("/commerce/orders", headers=foreign)).json()["items"] == []
            assert (await client.post(order_path + "/cancel", headers=foreign)).status_code == 404
            assert (await client.get(stock_path, headers=foreign)).status_code == 403
            assert (await client.get(stock_path)).json()["reserved"] == 2
            assert (await client.get("/commerce/cart")).json()["items"] == []
            # Published current price can change; an order keeps its transaction price.
            assert (
                await client.put(
                    product_path,
                    json={
                        "client_request_id": str(uuid4()),
                        "expected_version": 2,
                        "name": "新商品名",
                        "description": "新内容",
                        "price_minor": 15900,
                        "currency": "CNY",
                    },
                )
            ).status_code == 200
            assert (
                await client.post(
                    product_path + "/publish",
                    json={
                        "client_request_id": str(uuid4()),
                        "expected_version": 3,
                    },
                )
            ).status_code == 200
            harness.responses.extend(
                [
                    {
                        "object": "response",
                        "status": "completed",
                        "output": [
                            {
                                "type": "function_call",
                                "id": "fc_purchase",
                                "call_id": "call_purchase",
                                "name": "get_order",
                                "status": "completed",
                                "arguments": json.dumps({"order_no": order["order_no"]}),
                            }
                        ],
                    },
                    answer_response("订单待付款。成交总额为258元。"),
                ]
            )
            chat = await client.post(
                "/agent/chat",
                json={
                    "client_request_id": str(uuid4()),
                    "message": "查看订单 " + order["order_no"],
                },
            )
            assert chat.status_code == 200, chat.text
            model_input = harness.model_inputs[-1]["input"]
            assert isinstance(model_input, list)
            outputs = [item for item in model_input if item.get("type") == "function_call_output"]
            tool = json.loads(outputs[0]["output"])
            assert tool["output"]["total_amount_minor"] == 25800
            assert tool["output"]["items"][0]["unit_price_minor"] == 12900
            assert "测试地址" not in json.dumps(harness.model_inputs, ensure_ascii=False)
            assert "13800000000" not in json.dumps(harness.model_inputs)
        restarted = harness.app()
        async with (
            app_lifespan(restarted),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(restarted),
                base_url="http://test",
                headers=headers,
            ) as client,
        ):
            replay = await client.post("/commerce/checkout", json=body)
            assert replay.status_code == 200 and replay.json() == order
            assert (await client.get(order_path)).json() == order
            assert len((await client.get("/commerce/orders")).json()["items"]) == 1
            cancelled = await client.post(order_path + "/cancel")
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            assert (await client.post("/commerce/checkout", json=body)).json() == cancelled.json()
            assert (await client.get(stock_path)).json()["available"] == 5
        assert "PRIVATE-STOCK-REASON" not in caplog.text
        assert "PRIVATE-INVALID" not in caplog.text
        assert "测试地址" not in caplog.text and "13800000000" not in caplog.text
    finally:
        await engine.dispose()
