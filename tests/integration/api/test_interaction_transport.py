from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from tests.agent.application.test_interaction_transport import ContextRunner
from tests.api.test_app import AlwaysReadyProbe
from tests.integration.sessions.test_session_store import seed_owner


@pytest.mark.integration
@pytest.mark.asyncio
async def test_http_durable_context_is_restored_and_changed_retry_conflicts(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    runner = ContextRunner()
    service = PersistentAgentChatService(runner, store)
    app = create_http_app(app_name="durable-interaction-transport")
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    install_api_dependencies(app, ApiDependencies(
        AgentChatService(runner), StaticActorResolver(actor), AlwaysReadyProbe(), service,
    ))
    page = UiContext(page="shop", filters={"max_price": "300"})
    request_id = str(uuid4())
    payload = {
        "message": "比较一下", "client_request_id": request_id,
        "ui_context": page.model_dump(mode="json"),
    }
    try:
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            submitted = await client.post("/agent/requests", json=payload)
            assert submitted.status_code == 202
            changed = await client.post("/agent/requests", json={
                **payload, "ui_context": {"page": "purchases"},
            })
            assert changed.status_code == 409
            assert changed.json()["error"]["code"] == "REQUEST_CONFLICT"
            restored = await client.get(f"/agent/requests/{request_id}/input")
            assert restored.status_code == 200
            assert UiContext.model_validate(restored.json()["ui_context"]) == page
            assert await service.work_once()
            result = await client.get(f"/agent/requests/{request_id}/result")
            assert result.status_code == 200
            assert runner.contexts == [page]
            assert result.json()["workflow"]["id"] == submitted.json()["run_id"]
            replay = await client.post("/agent/requests", json=payload)
            assert replay.status_code == 200
            assert replay.json()["workflow"] == result.json()["workflow"]
            assert len(runner.contexts) == 1
    finally:
        await engine.dispose()
