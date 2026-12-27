from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.api.schemas.agent_chat import AgentChatRequest
from ecommerce_agent.security.actor import ActorContext
from tests.agent.application.test_interaction_transport import ContextRunner, ContextStore
from tests.api.test_app import AlwaysReadyProbe


def test_chat_request_validates_the_shared_context_contract() -> None:
    page = UiContext(page="shop", filters={"max_price": "300"})
    request = AgentChatRequest(message="比较一下", ui_context=page)
    assert request.ui_context == page
    with pytest.raises(ValidationError):
        AgentChatRequest.model_validate({"message": "比较一下", "ui_context": {
            "page": "shop", "selection": [{"kind": "product", "id": str(uuid4())}] * 9,
        }})


@pytest.mark.asyncio
async def test_chat_http_passes_page_snapshot_and_exposes_workflow() -> None:
    store = ContextStore()
    runner = ContextRunner()
    app = create_http_app(app_name="interaction-transport")
    actor = ActorContext(uuid4(), uuid4(), "verified-subject")
    install_api_dependencies(app, ApiDependencies(
        AgentChatService(runner), StaticActorResolver(actor), AlwaysReadyProbe(),
        persistent_chat_service=PersistentAgentChatService(runner, store),
    ))
    page = {"page": "shop", "filters": {"max_price": "300"}}
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/agent/chat", json={
            "message": "比较一下", "ui_context": page,
        })
    assert response.status_code == 200
    assert runner.contexts == [UiContext.model_validate(page)]
    assert response.json()["workflow"]["id"] == response.json()["run_id"]


@pytest.mark.asyncio
async def test_stateless_chat_rejects_unverifiable_workflow_continuation() -> None:
    runner = ContextRunner()
    app = create_http_app(app_name="stateless-workflow")
    install_api_dependencies(app, ApiDependencies(
        AgentChatService(runner),
        StaticActorResolver(ActorContext(uuid4(), uuid4(), "verified-subject")),
        AlwaysReadyProbe(),
    ))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/agent/chat", json={
            "message": "继续", "ui_context": {"page": "agent", "workflow_id": str(uuid4())},
        })
    assert response.status_code == 422
    assert runner.contexts == []
