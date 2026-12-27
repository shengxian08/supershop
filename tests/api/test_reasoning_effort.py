from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.preferences import ReasoningEffort
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.security.actor import ActorContext
from tests.agent.application.test_persistent_service import RecordingStore
from tests.agent.application.test_reasoning_effort_transport import EFFORTS, EffortRunner
from tests.api.test_app import AlwaysReadyProbe


def effort_app(*, persistent: bool) -> tuple[FastAPI, EffortRunner, RecordingStore]:
    store, runner = RecordingStore(), EffortRunner()
    app = create_http_app(app_name="reasoning-effort-contract")
    install_api_dependencies(app, ApiDependencies(
        AgentChatService(runner), StaticActorResolver(ActorContext(uuid4(), uuid4(), "actor")),
        AlwaysReadyProbe(),
        persistent_chat_service=PersistentAgentChatService(runner, store) if persistent else None,
    ))
    return app, runner, store


@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("effort", EFFORTS)
@pytest.mark.asyncio
async def test_chat_transports_each_real_effort_gear(
    persistent: bool, effort: ReasoningEffort,
) -> None:
    app, runner, store = effort_app(persistent=persistent)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/agent/chat", json={
            "message": "check order", "reasoning_effort": effort, "response_mode": "concise",
        })
    assert response.status_code == 200
    assert runner.efforts == [effort]
    if persistent:
        assert store.begins[0].reasoning_effort == effort
        assert store.begins[0].response_mode == "concise"


@pytest.mark.parametrize("path", ["/agent/chat", "/agent/requests"])
@pytest.mark.parametrize("invalid", ["none", "max", "HIGH", 1, True, {"effort": "high"}])
@pytest.mark.asyncio
async def test_invalid_effort_is_rejected_before_admission_or_runner(
    path: str, invalid: object,
) -> None:
    app, runner, store = effort_app(persistent=True)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post(path, json={
            "message": "check order", "client_request_id": str(uuid4()),
            "reasoning_effort": invalid,
        })
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert not runner.efforts and not store.begins
