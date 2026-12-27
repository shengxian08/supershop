import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from io import StringIO
from typing import cast
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES
from ecommerce_agent.agent.runtime.context import DEFAULT_SYSTEM_PROMPT, REFERENCE_INSTRUCTIONS
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.models import (
    CustomerRow,
    OrderRow,
    ShipmentEventRow,
    ShipmentRow,
    TenantRow,
)
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.modules.ordering.models import OrderStatus, ShipmentStatus
from ecommerce_agent.observability.logging import JsonFormatter
from tests.integration.ordering_data import (
    CUSTOMER_A,
    TENANT_A,
    TENANT_B,
    reset_ordering_data,
    seed_shipped_order,
)

_API_KEY = "sk-task-7-fake-key"
_MODEL = "gpt-task-7"
_PROMPT = "Task 7 private prompt: where is order 10086?"
_PREAMBLE = "I will look that up."
_ENCRYPTED_REASONING = "task-7-encrypted-reasoning-sentinel"
_CALL_ID = "call_order_status_e2e"
_PRIVATE_SHIPMENT_SENTINEL = "Tenant B private shipment"
_TENANT_B_ORDER = UUID("10000000-0000-0000-0000-000000000003")
_TENANT_B_SHIPMENT = UUID("20000000-0000-0000-0000-000000000003")
_TENANT_B_EVENT = UUID("30000000-0000-0000-0000-000000000003")


class JsonStream(httpx.AsyncByteStream):
    """A fresh raw stream, matching the provider's streamed-response contract."""

    def __init__(self, payload: dict[str, object]) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._body

    async def aclose(self) -> None:
        return None


def checked_out_connections(engine: AsyncEngine) -> int:
    checkedout = getattr(engine.pool, "checkedout", None)
    assert callable(checkedout)
    return cast(Callable[[], int], checkedout)()


async def seed_orders(database_url: str) -> None:
    """Seed tenant-isolated duplicate order numbers in the disposable database."""

    engine = build_async_engine(DatabaseOptions(url=database_url))
    try:
        session_factory = build_session_factory(engine)
        await reset_ordering_data(session_factory)
        await seed_shipped_order(session_factory)
        async with session_factory() as session:
            session.add(TenantRow(id=TENANT_B))
            await session.flush()
            session.add(CustomerRow(tenant_id=TENANT_B, id=CUSTOMER_A))
            await session.flush()
            session.add(
                OrderRow(
                    tenant_id=TENANT_B,
                    id=_TENANT_B_ORDER,
                    customer_id=CUSTOMER_A,
                    order_no="10086",
                    status=OrderStatus.DELIVERED.value,
                    created_at=datetime(2026, 9, 1, 3, 0, tzinfo=UTC),
                )
            )
            await session.flush()
            session.add(
                ShipmentRow(
                    tenant_id=TENANT_B,
                    id=_TENANT_B_SHIPMENT,
                    order_id=_TENANT_B_ORDER,
                    carrier=_PRIVATE_SHIPMENT_SENTINEL,
                    tracking_number="TENANT-B-PRIVATE-TRACKING",
                    status=ShipmentStatus.DELIVERED.value,
                    estimated_delivery_at=None,
                    created_at=datetime(2026, 9, 1, 4, 0, tzinfo=UTC),
                )
            )
            await session.flush()
            session.add(
                ShipmentEventRow(
                    tenant_id=TENANT_B,
                    id=_TENANT_B_EVENT,
                    shipment_id=_TENANT_B_SHIPMENT,
                    description="Tenant B private delivery event",
                    occurred_at=datetime(2026, 9, 1, 5, 0, tzinfo=UTC),
                    location="Private location",
                )
            )
            await session.commit()
    finally:
        await engine.dispose()


def first_provider_response() -> dict[str, object]:
    return {
        "object": "response",
        "status": "completed",
        "output": [
            {
                "type": "reasoning",
                "id": "rs_task_7",
                "summary": [],
                "encrypted_content": _ENCRYPTED_REASONING,
                "status": "completed",
            },
            {
                "type": "message",
                "id": "msg_task_7",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {
                        "type": "output_text",
                        "text": _PREAMBLE,
                        "annotations": [],
                    }
                ],
            },
            {
                "type": "function_call",
                "id": "fc_task_7",
                "call_id": _CALL_ID,
                "name": "get_order_status",
                "arguments": '{"order_no":"10086"}',
                "status": "completed",
            },
        ],
    }


def second_provider_response() -> dict[str, object]:
    return {
        "object": "response",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg_task_7_final",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {
                        "type": "output_text",
                        "text": "Order 10086 is in transit.",
                        "annotations": [],
                    }
                ],
            }
        ],
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_openai_agent_chat_replays_continuation_and_keeps_tenant_data_private(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the complete application path with PostgreSQL and MockTransport."""

    await seed_orders(migrated_postgres_url)
    real_build_engine = build_async_engine
    application_engines: list[AsyncEngine] = []
    outbound_requests: list[httpx.Request] = []
    checked_out_during_second_model_call: int | None = None

    def capture_engine(options: DatabaseOptions) -> AsyncEngine:
        engine = real_build_engine(options)
        application_engines.append(engine)
        return engine

    async def model_handler(request: httpx.Request) -> httpx.Response:
        nonlocal checked_out_during_second_model_call
        outbound_requests.append(request)
        if len(outbound_requests) == 2:
            checked_out_during_second_model_call = checked_out_connections(
                application_engines[0]
            )
            return httpx.Response(200, stream=JsonStream(second_provider_response()))
        assert len(outbound_requests) == 1
        return httpx.Response(200, stream=JsonStream(first_provider_response()))

    logger = logging.getLogger("ecommerce_agent")
    original_handlers = list(logger.handlers)
    original_level = logger.level
    original_propagate = logger.propagate
    log_stream = StringIO()
    handler = logging.StreamHandler(log_stream)
    handler.setLevel(logging.INFO)
    handler.setFormatter(JsonFormatter())
    logger.handlers[:] = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False

    monkeypatch.setattr(bootstrap, "build_async_engine", capture_engine)
    monkeypatch.setattr(bootstrap, "configure_logging", lambda level: None)
    client: httpx.AsyncClient | None = None

    try:
        client = httpx.AsyncClient(transport=httpx.MockTransport(model_handler))
        provider = OpenAIResponsesModelProvider(
            client=client,
            options=OpenAIResponsesOptions(
                api_key=SecretStr(_API_KEY),
                model=_MODEL,
                max_output_tokens=321,
                max_response_bytes=32_768,
            ),
        )
        app = bootstrap.create_app(
            settings=Settings(
                environment=AppEnvironment.TESTING,
                database_url=SecretStr(migrated_postgres_url),
                development_tenant_id=TENANT_A,
                development_customer_id=CUSTOMER_A,
            ),
            model_provider=provider,
        )
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as api_client:
                readiness = await api_client.get("/health/ready")
                response = await api_client.post("/agent/chat", json={"message": _PROMPT})
            assert checked_out_connections(application_engines[0]) == 0
            assert not client.is_closed

        assert not client.is_closed
        assert readiness.status_code == 200
        assert readiness.json() == {"status": "ok"}
        assert response.status_code == 200
        response_body = response.json()
        assert response_body["status"] == "success"
        assert response_body["answer"] == "Order 10086 is in transit."
        assert response_body["model_steps"] == 2
        assert response_body["tool_calls"] == 1
        run_id = UUID(response_body["run_id"])
        trace_id = UUID(response.headers["X-Trace-ID"])

        assert len(application_engines) == 1
        assert checked_out_during_second_model_call == 0
        assert checked_out_connections(application_engines[0]) == 0
        assert len(outbound_requests) == 2

        first_request, second_request = outbound_requests
        for request in outbound_requests:
            assert request.method == "POST"
            assert str(request.url) == "https://api.openai.com/v1/responses"
            assert request.headers["authorization"] == f"Bearer {_API_KEY}"
            assert request.headers["accept"] == "application/json"
            assert request.headers["content-type"] == "application/json"
            assert request.headers["accept-encoding"] == "identity"

        first_payload = json.loads(first_request.content)
        second_payload = json.loads(second_request.content)
        expected_request_options = {
            "model": _MODEL,
            "instructions": (DEFAULT_SYSTEM_PROMPT + "\n\n" + REFERENCE_INSTRUCTIONS
                + "\n<SESSION_REFERENCE_DATA>\n" + EMPTY_REFERENCES.model_dump_json()
                + "\n</SESSION_REFERENCE_DATA>"),
            "tool_choice": "auto",
            "parallel_tool_calls": False,
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "truncation": "disabled",
            "max_output_tokens": 321,
        }
        for payload in (first_payload, second_payload):
            assert {key: payload[key] for key in expected_request_options} == (
                expected_request_options
            )
            tools_by_name = {tool["name"]: tool for tool in payload["tools"]}
            assert set(tools_by_name) == {
                "get_order", "get_order_status", "search_products", "get_product_detail",
            }
            status_tool = tools_by_name["get_order_status"]
            assert status_tool["type"] == "function"
            assert status_tool["strict"] is True
            parameters = status_tool["parameters"]
            assert parameters["type"] == "object"
            assert parameters["required"] == ["order_no"]
            assert parameters["additionalProperties"] is False
            assert set(parameters["properties"]) == {"order_no"}
            assert parameters["properties"]["order_no"]["type"] == "string"
            serialized_payload = json.dumps(payload, sort_keys=True)
            assert str(TENANT_A) not in serialized_payload
            assert str(CUSTOMER_A) not in serialized_payload
            assert str(trace_id) not in serialized_payload
            assert str(run_id) not in serialized_payload

        user_input = {
            "role": "user",
            "content": [{"type": "input_text", "text": _PROMPT}],
        }
        assert first_payload["input"] == [user_input]
        continuation = first_provider_response()["output"]
        assert isinstance(continuation, list)
        expected_tool_output = {
            "order_no": "10086",
            "status": "shipped",
            "shipment": {
                "carrier": "SF Express",
                "tracking_number": "SF1234567890",
                "status": "in_transit",
                "latest_event": {
                    "description": "Arrived at Shanghai distribution center",
                    "occurred_at": "2026-08-31T02:30:00Z",
                    "location": "Shanghai",
                },
                "estimated_delivery_at": "2026-09-01T10:00:00Z",
            },
        }
        expected_tool_success = {
            "status": "success",
            "tool_call_id": _CALL_ID,
            "tool_name": "get_order_status",
            "output": expected_tool_output,
        }
        expected_function_output = {
            "type": "function_call_output",
            "call_id": _CALL_ID,
            "output": json.dumps(
                expected_tool_success,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
        }
        assert second_payload["input"] == [
            user_input,
            *continuation,
            expected_function_output,
        ]
        assert [item["type"] for item in second_payload["input"][1:]] == [
            "reasoning",
            "message",
            "function_call",
            "function_call_output",
        ]
        assert second_payload["input"].count(continuation[0]) == 1
        assert second_payload["input"].count(continuation[1]) == 1
        assert second_payload["input"].count(continuation[2]) == 1
        assert _PREAMBLE not in response_body["answer"]
        assert _PRIVATE_SHIPMENT_SENTINEL not in second_payload["input"][4]["output"]

        records = [
            json.loads(line)
            for line in log_stream.getvalue().splitlines()
            if line.strip()
        ]
        assert [record["event"] for record in records] == [
            "agent_chat_started",
            "model_call_started",
            "model_call_completed",
            "tool_execution_started",
            "tool_execution_completed",
            "model_call_started",
            "model_call_completed",
            "agent_chat_completed",
        ]
        assert {record["trace_id"] for record in records} == {str(trace_id)}
        assert {record["run_id"] for record in records} == {str(run_id)}
        assert [
            record["model_step"]
            for record in records
            if record["event"].startswith(("model_call_", "tool_execution_"))
        ] == [1, 1, 1, 1, 2, 2]
        tool_records = [
            record for record in records if record["event"].startswith("tool_execution_")
        ]
        assert len(tool_records) == 2
        assert tool_records[0]["tool_execution_id"] == tool_records[1]["tool_execution_id"]
        assert UUID(tool_records[0]["tool_execution_id"])
        assert all(
            record["duration_ms"] >= 0
            for record in records
            if record["event"].endswith(("completed", "failed", "cancelled"))
        )
        completed = records[-1]
        assert completed["tenant_id"] == str(TENANT_A)
        assert completed["customer_id"] == str(CUSTOMER_A)
        assert completed["http_method"] == "POST"
        assert completed["http_path"] == "/agent/chat"
        assert completed["http_status"] == 200
        assert completed["model_steps"] == 2
        assert completed["tool_calls"] == 1

        logs = log_stream.getvalue()
        for secret_or_private_value in (
            _API_KEY,
            _PROMPT,
            _ENCRYPTED_REASONING,
            _CALL_ID,
            "SF1234567890",
            "Shanghai distribution center",
            _PRIVATE_SHIPMENT_SENTINEL,
        ):
            assert secret_or_private_value not in logs
    finally:
        if client is not None:
            await client.aclose()
        logger.handlers[:] = original_handlers
        logger.setLevel(original_level)
        logger.propagate = original_propagate
        handler.close()
