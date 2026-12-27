import asyncio
from collections.abc import Mapping
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.contracts import ModelToolCall
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import JsonValue, ToolCallRequest, ToolContext, ToolDefinition
from tests.agent.runtime.test_runtime import CooperativeBlockingTool, WaitingProvider, runtime
from tests.api.test_app import AlwaysReadyProbe
from tests.integration.sessions.test_session_store import seed_owner


class WaitingTool(CooperativeBlockingTool):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    @property
    def definition(self) -> ToolDefinition:
        return super().definition.model_copy(update={"name": "get_order_status"})

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.started.set()
        return await super().invoke(context=context, arguments=arguments)


@pytest.mark.parametrize(
    "stage,cancel_method", [("model", "api"), ("tool", "api"), ("tool", "caller")]
)
@pytest.mark.integration
@pytest.mark.asyncio
async def test_poll_and_cancel_slow_model_via_http(
    migrated_postgres_url: str, stage: str, cancel_method: str
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    provider: WaitingProvider | WaitingTool
    if stage == "model":
        provider = WaitingProvider()
        runner = runtime(provider)
    else:
        provider = WaitingTool()
        call = ModelToolCall(
            usage=ModelUsage(input_tokens=10, output_tokens=5),
            request=ToolCallRequest(
                tool_call_id="slow-call", name="get_order_status", arguments={}
            ),
        )
        runner = runtime(ScriptedModelProvider((call,)), provider)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    service = PersistentAgentChatService(runner, store)
    app = create_http_app(app_name="execution-test")
    install_api_dependencies(
        app,
        ApiDependencies(
            AgentChatService(runner),
            StaticActorResolver(ActorContext(owner.tenant_id, owner.customer_id, owner.subject)),
            AlwaysReadyProbe(),
            persistent_chat_service=service,
        ),
    )
    try:
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            request_id = uuid4()
            missing = await client.get(f"/agent/requests/{request_id}")
            assert missing.status_code == 404
            pending = asyncio.create_task(
                client.post(
                    "/agent/chat",
                    json={"message": "private-sentinel", "client_request_id": str(request_id)},
                )
            )
            await asyncio.wait_for(provider.started.wait(), 2)
            progress = await client.get(f"/agent/requests/{request_id}")
            assert progress.status_code == 200
            snapshot = progress.json()
            assert snapshot["stage"] == stage and snapshot["model_step_count"] == 1
            assert snapshot["usage"]["input_tokens"] == (10 if stage == "tool" else None)
            assert "private-sentinel" not in progress.text
            if cancel_method == "caller":
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            else:
                accepted = await client.post(f"/agent/requests/{request_id}/cancel")
                assert accepted.status_code == 200 and accepted.json()["cancel_requested"]
                result = await asyncio.wait_for(pending, 3)
                assert result.status_code == 409
            await asyncio.wait_for(provider.cancelled.wait(), 1)
            final = await client.get(f"/agent/requests/{request_id}")
            assert final.json()["status"] == "interrupted"
            if stage == "tool":
                assert final.json()["usage"]["complete"] is True
                async with engine.connect() as connection:
                    charge = await connection.scalar(
                        text("SELECT charged_tokens FROM agent_runs WHERE id=:id"),
                        {"id": final.json()["run_id"]},
                    )
                assert charge == 15
            assert final.json()["progress_sequence"] > snapshot["progress_sequence"]
            turns = await client.get(f"/agent/sessions/{snapshot['session_id']}/turns")
            assert turns.json()["turns"] == []
            assert final.headers["cache-control"] == "no-store"
            assert (await client.post(f"/agent/requests/{request_id}/cancel")).json()[
                "status"
            ] == "interrupted"
    finally:
        await engine.dispose()
