from collections.abc import Callable
from typing import cast
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ToolResultMessage,
)
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolFailure,
    ToolSuccess,
    to_mutable_json_value,
)
from tests.integration.ordering_data import (
    CUSTOMER_A,
    CUSTOMER_B,
    TENANT_A,
    TENANT_B,
    reset_ordering_data,
    seed_shipped_order,
)


def checked_out_connections(engine: AsyncEngine) -> int:
    checkedout = getattr(engine.pool, "checkedout", None)
    assert callable(checkedout)
    return cast(Callable[[], int], checkedout)()


class PoolCheckingScriptedProvider(ScriptedModelProvider):
    def __init__(
        self,
        responses: tuple[ModelResponse, ...],
        engine: Callable[[], AsyncEngine],
    ) -> None:
        super().__init__(responses)
        self._engine = engine
        self.checked_out_on_second_model_step: int | None = None

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if len(self.requests) == 1:
            self.checked_out_on_second_model_step = checked_out_connections(
                self._engine()
            )
        return await super().generate(request)


async def prepare_shipped_order(database_url: str) -> None:
    engine = build_async_engine(DatabaseOptions(url=database_url))
    try:
        session_factory = build_session_factory(engine)
        await reset_ordering_data(session_factory)
        await seed_shipped_order(session_factory)
    finally:
        await engine.dispose()


def tool_call(call_id: str = "call_order_status") -> ModelToolCall:
    return ModelToolCall(
        request=ToolCallRequest(
            tool_call_id=call_id,
            name="get_order_status",
            arguments={"order_no": "10086"},
        )
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_agent_chat_observes_real_postgresql_order_before_answer(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await prepare_shipped_order(migrated_postgres_url)
    real_build_engine = build_async_engine
    application_engines: list[AsyncEngine] = []

    def capture_engine(options: DatabaseOptions) -> AsyncEngine:
        engine = real_build_engine(options)
        application_engines.append(engine)
        return engine

    monkeypatch.setattr(bootstrap, "build_async_engine", capture_engine)
    monkeypatch.setattr(bootstrap, "configure_logging", lambda level: None)
    provider = PoolCheckingScriptedProvider(
        (
            tool_call(),
            ModelAnswer(content="Order 10086 is in transit."),
        ),
        engine=lambda: application_engines[0],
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
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            readiness = await client.get("/health/ready")
            checked_out_after_readiness = checked_out_connections(
                application_engines[0]
            )
            rejected = await client.post(
                "/agent/chat",
                json={
                    "message": "Where is order 10086?",
                    "customer_id": str(CUSTOMER_B),
                },
            )
            response = await client.post(
                "/agent/chat",
                json={"message": "Where is order 10086?"},
            )

    assert readiness.status_code == 200
    assert readiness.json() == {"status": "ok"}
    assert checked_out_after_readiness == 0
    assert rejected.status_code == 422
    assert response.status_code == 200
    assert response.json()["answer"] == "Order 10086 is in transit."
    assert len(provider.requests) == 2
    observation = provider.requests[1].messages[-1]
    assert isinstance(observation, ToolResultMessage)
    assert isinstance(observation.result, ToolSuccess)
    assert observation.result.tool_call_id == "call_order_status"
    output = to_mutable_json_value(observation.result.output)
    assert isinstance(output, dict)
    assert output["order_no"] == "10086"
    assert output["status"] == "shipped"
    shipment = output["shipment"]
    assert isinstance(shipment, dict)
    assert shipment["carrier"] == "SF Express"
    assert shipment["tracking_number"] == "SF1234567890"
    assert shipment["status"] == "in_transit"
    latest_event = shipment["latest_event"]
    assert isinstance(latest_event, dict)
    assert latest_event["description"] == (
        "Arrived at Shanghai distribution center"
    )
    assert provider.checked_out_on_second_model_step == 0
    assert len(application_engines) == 1
    assert checked_out_connections(application_engines[0]) == 0


@pytest.mark.parametrize(
    ("tenant_id", "customer_id"),
    (
        (TENANT_A, CUSTOMER_B),
        (TENANT_B, CUSTOMER_A),
    ),
)
@pytest.mark.integration
@pytest.mark.asyncio
async def test_agent_chat_cannot_observe_another_actors_order(
    tenant_id: UUID,
    customer_id: UUID,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await prepare_shipped_order(migrated_postgres_url)
    monkeypatch.setattr(bootstrap, "configure_logging", lambda level: None)
    provider = ScriptedModelProvider(
        (
            tool_call("call_unauthorized"),
            ModelAnswer(content="The order was not found."),
        )
    )
    app = bootstrap.create_app(
        settings=Settings(
            environment=AppEnvironment.TESTING,
            database_url=SecretStr(migrated_postgres_url),
            development_tenant_id=tenant_id,
            development_customer_id=customer_id,
        ),
        model_provider=provider,
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/agent/chat",
                json={"message": "Where is order 10086?"},
            )

    assert response.status_code == 200
    assert response.json()["answer"] == "The order was not found."
    observation = provider.requests[1].messages[-1]
    assert isinstance(observation, ToolResultMessage)
    assert isinstance(observation.result, ToolFailure)
    assert observation.result.tool_call_id == "call_unauthorized"
    assert observation.result.error.code == "ORDER_NOT_FOUND"
    assert "SF1234567890" not in observation.model_dump_json()
    assert "Shanghai" not in observation.model_dump_json()
    assert "SF1234567890" not in response.text
    assert "Shanghai" not in response.text
