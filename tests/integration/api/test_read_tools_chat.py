"""The four business tools exercised through real SQL and the Responses protocol."""

import json
import logging
from io import StringIO
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.models import OrderItemRow, OrderRow, ProductRow
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.observability.logging import JsonFormatter
from tests.integration.api.test_openai_agent_chat import (
    JsonStream,
    checked_out_connections,
    seed_orders,
)
from tests.integration.ordering_data import CUSTOMER_A, CUSTOMER_B, ORDER_A, TENANT_A, TENANT_B

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PRODUCT_ID = UUID("40000000-0000-0000-0000-000000000001")
INACTIVE_ID = UUID("40000000-0000-0000-0000-000000000002")
PRIVATE_ID = UUID("40000000-0000-0000-0000-000000000003")
PRIVATE = "other-tenant-product-secret"
INACTIVE = "inactive-product-secret"
PROMPT = "Compare the headphones now with my order 10086 and tell me its shipping status."
ANSWER = "The catalog price is 12900 CNY minor units; your order snapshot is 9900. It is shipped."


async def seed_commerce(database_url: str) -> None:
    await seed_orders(database_url)
    engine = build_async_engine(DatabaseOptions(url=database_url))
    try:
        factory = build_session_factory(engine)
        async with factory() as session:
            session.add_all([
                ProductRow(
                    tenant_id=TENANT_A, id=PRODUCT_ID, sku="HEADPHONE-01",
                    name="Headphones new edition", description="Current catalog description",
                    price_minor=12_900, currency="CNY", is_active=True,
                ),
                ProductRow(
                    tenant_id=TENANT_A, id=INACTIVE_ID, sku="HEADPHONE-02",
                    name=INACTIVE, description=INACTIVE, price_minor=1,
                    currency="CNY", is_active=False,
                ),
                ProductRow(
                    tenant_id=TENANT_B, id=PRIVATE_ID, sku="HEADPHONE-01",
                    name=PRIVATE, description=PRIVATE, price_minor=2,
                    currency="CNY", is_active=True,
                ),
                OrderItemRow(
                    tenant_id=TENANT_A, order_id=ORDER_A, line_no=1,
                    sku_snapshot="HEADPHONE-01", product_name_snapshot="Headphones original",
                    quantity=1, unit_price_minor=9_900,
                ),
            ])
            await session.execute(
                update(OrderRow)
                .where(OrderRow.tenant_id == TENANT_A, OrderRow.id == ORDER_A)
                .values(currency="CNY", total_amount_minor=9_900)
            )
            await session.commit()
    finally:
        await engine.dispose()


def model_call(step: int, tool: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "object": "response", "status": "completed",
        "output": [{
            "type": "function_call", "id": f"fc_read_{step}", "call_id": f"call_read_{step}",
            "name": tool, "arguments": json.dumps(arguments), "status": "completed",
        }],
    }


def model_answer(text: str) -> dict[str, object]:
    return {
        "object": "response", "status": "completed",
        "output": [{
            "type": "message", "id": "msg_read_final", "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        }],
    }


async def test_four_tools_replay_real_observations_and_release_sessions_between_steps(
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_commerce(migrated_postgres_url)
    engines: list[AsyncEngine] = []
    payloads: list[dict[str, object]] = []
    responses = [
        model_call(0, "search_products", {"query": "headphone", "limit": 5, "offset": 0}),
        model_call(1, "get_product_detail", {"product_id": str(PRODUCT_ID)}),
        model_call(2, "get_order", {"order_no": "10086"}),
        model_call(3, "get_order_status", {"order_no": "10086"}),
        model_answer(ANSWER),
    ]

    def capture_engine(options: DatabaseOptions) -> AsyncEngine:
        engine = build_async_engine(options)
        engines.append(engine)
        return engine

    def model_handler(request: httpx.Request) -> httpx.Response:
        assert checked_out_connections(engines[0]) == 0
        payloads.append(json.loads(request.content))
        assert len(payloads) <= len(responses)
        return httpx.Response(200, stream=JsonStream(responses[len(payloads) - 1]))

    monkeypatch.setattr(bootstrap, "build_async_engine", capture_engine)
    monkeypatch.setattr(bootstrap, "configure_logging", lambda level: None)
    logger = logging.getLogger("ecommerce_agent")
    original_handlers, original_level, original_propagate = (
        list(logger.handlers), logger.level, logger.propagate,
    )
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger.handlers[:] = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(model_handler)) as model_client:
            provider = OpenAIResponsesModelProvider(
                client=model_client,
                options=OpenAIResponsesOptions(
                    api_key=SecretStr("fake-read-tools-key"), model="mock-read-tools",
                    max_output_tokens=1_000, max_response_bytes=32_768,
                ),
            )
            app = bootstrap.create_app(
                settings=Settings(
                    environment=AppEnvironment.TESTING,
                    database_url=SecretStr(migrated_postgres_url),
                    development_tenant_id=TENANT_A, development_customer_id=CUSTOMER_A,
                ),
                model_provider=provider,
            )
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
                as client,
            ):
                response = await client.post("/agent/chat", json={"message": PROMPT})
            assert not model_client.is_closed
    finally:
        logger.handlers[:] = original_handlers
        logger.setLevel(original_level)
        logger.propagate = original_propagate
        handler.close()

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == ANSWER
    blocks = body["presentation"]["blocks"]
    assert body["presentation"]["version"] == 1
    assert [block["kind"] for block in blocks] == [
        "product_search", "product_detail", "order_detail", "order_status",
    ]
    assert blocks[1]["data"]["price_minor"] == 12900
    assert blocks[2]["data"]["total_amount_minor"] == 9900
    assert blocks[3]["data"]["shipment"]["tracking_number"] == "SF1234567890"
    assert "presentation" not in json.dumps(payloads)
    assert "presentation" not in stream.getvalue()
    assert (body["model_steps"], body["tool_calls"]) == (5, 4)
    assert len(payloads) == 5
    expected_input: list[object] = [{
        "role": "user", "content": [{"type": "input_text", "text": PROMPT}],
    }]
    observations = []
    for step, payload in enumerate(payloads):
        tools = payload["tools"]
        assert isinstance(tools, list)
        assert {tool["name"] for tool in tools} == {
            "search_products", "get_product_detail", "get_order", "get_order_status",
        }
        for tool in tools:
            assert tool["strict"] is True
            assert tool["parameters"]["additionalProperties"] is False
        if step:
            prior_output = responses[step - 1]["output"]
            assert isinstance(prior_output, list)
            expected_input.extend(prior_output)
            actual_input = payload["input"]
            assert isinstance(actual_input, list)
            result_item = actual_input[-1]
            assert result_item["type"] == "function_call_output"
            assert result_item["call_id"] == f"call_read_{step - 1}"
            observation = json.loads(result_item["output"])
            assert observation["status"] == "success"
            observations.append(observation["output"])
            expected_input.append(result_item)
        assert payload["input"] == expected_input
        serialized = json.dumps(payload)
        for private in (PRIVATE, INACTIVE, str(TENANT_A), str(CUSTOMER_A)):
            assert private not in serialized

    search, detail, order, status = observations
    assert [item["product_id"] for item in search["items"]] == [str(PRODUCT_ID)]
    assert search["has_more"] is False
    assert search["next_offset"] is None
    assert detail["price_minor"] == 12_900
    assert detail["name"] == "Headphones new edition"
    assert order["total_amount_minor"] == 9_900
    assert order["items"][0]["product_name_snapshot"] == "Headphones original"
    assert order["items"][0]["unit_price_minor"] == 9_900
    assert order["items_has_more"] is False
    assert status["shipment"]["tracking_number"] == "SF1234567890"
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert {record["trace_id"] for record in records} == {response.headers["X-Trace-ID"]}
    assert {record["run_id"] for record in records} == {body["run_id"]}
    assert sum(record["event"] == "tool_execution_completed" for record in records) == 4
    for private in (PROMPT, ANSWER, "fake-read-tools-key", PRIVATE, INACTIVE,
                    "Headphones original", "SF1234567890", "call_read_0"):
        assert private not in stream.getvalue()


@pytest.mark.parametrize(
    ("tool", "arguments", "customer", "error_code"),
    (
        ("get_order", {"order_no": "10086"}, CUSTOMER_B, "ORDER_NOT_FOUND"),
        ("get_product_detail", {"product_id": str(PRIVATE_ID)}, CUSTOMER_A, "PRODUCT_NOT_FOUND"),
        ("get_product_detail", {"product_id": str(INACTIVE_ID)}, CUSTOMER_A, "PRODUCT_NOT_FOUND"),
    ),
)
async def test_new_tools_reject_inaccessible_resources_through_http(
    migrated_postgres_url: str, tool: str, arguments: dict[str, object],
    customer: UUID, error_code: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bootstrap, "configure_logging", lambda level: None)
    await seed_commerce(migrated_postgres_url)
    observations: list[dict[str, object]] = []
    calls = 0

    def model_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, stream=JsonStream(model_call(0, tool, arguments)))
        assert calls == 2
        payload = json.loads(request.content)
        observations.append(json.loads(payload["input"][-1]["output"]))
        return httpx.Response(200, stream=JsonStream(model_answer("Resource was not found.")))

    async with httpx.AsyncClient(transport=httpx.MockTransport(model_handler)) as model_client:
        app = bootstrap.create_app(
            settings=Settings(
                environment=AppEnvironment.TESTING,
                database_url=SecretStr(migrated_postgres_url),
                development_tenant_id=TENANT_A, development_customer_id=customer,
            ),
            model_provider=OpenAIResponsesModelProvider(
                client=model_client,
                options=OpenAIResponsesOptions(
                    api_key=SecretStr("fake-read-tools-key"), model="mock-read-tools",
                    max_output_tokens=1_000, max_response_bytes=32_768,
                ),
            ),
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
            as client,
        ):
            response = await client.post("/agent/chat", json={"message": "Find this resource"})

    assert response.status_code == 200
    assert len(observations) == 1
    result = observations[0]
    assert result["status"] == "error"
    error = result["error"]
    assert isinstance(error, dict)
    assert error["code"] == error_code
    for private in (PRIVATE, INACTIVE, "Headphones original", "SF1234567890"):
        assert private not in json.dumps(result)
        assert private not in response.text
