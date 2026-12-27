from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from tests.api.test_app import AlwaysReadyProbe
from tests.integration.sessions.test_durable_queue import DurableRunner
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_submit_poll_input_result_and_scoped_absence(migrated_postgres_url: str) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    runner = DurableRunner()
    service = PersistentAgentChatService(runner, store)
    app = create_http_app(app_name="durable-contract")
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)

    def install(identity: ActorContext) -> None:
        install_api_dependencies(
            app,
            ApiDependencies(
                AgentChatService(runner), StaticActorResolver(identity), AlwaysReadyProbe(), service
            ),
        )

    install(actor)
    try:
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            request_id = str(uuid4())
            payload = {"message": "private question", "client_request_id": request_id}
            response = await client.post("/agent/requests", json=payload)
            assert response.status_code == 202
            assert runner.calls == []
            assert response.json()["stage"] == "queued"
            assert "message" not in response.text
            assert (await client.post("/agent/requests", json=payload)).status_code == 202
            assert (
                await client.post("/agent/requests", json={"message": "question"})
            ).status_code == 422
            pending = await client.get(f"/agent/requests/{request_id}/result")
            assert pending.status_code == 409
            assert pending.json()["error"]["code"] == "REQUEST_IN_PROGRESS"
            original = await client.get(f"/agent/requests/{request_id}/input")
            assert original.json() == {**payload, "session_id": response.json()["session_id"]}
            assert original.headers["cache-control"] == "no-store"
            assert await service.work_once()
            result = await client.get(f"/agent/requests/{request_id}/result")
            assert result.status_code == 200
            assert result.json()["answer"] == "done"
            assert result.json()["trace_id"] == response.json()["trace_id"]
            assert (await client.post("/agent/requests", json=payload)).status_code == 200
            install(ActorContext(owner.tenant_id, owner.customer_id, "wrong-subject"))
            for path in ("input", "result"):
                denied = await client.get(f"/agent/requests/{request_id}/{path}")
                absent = await client.get(f"/agent/requests/{uuid4()}/{path}")
                assert denied.status_code == absent.status_code == 404
                assert denied.json()["error"] == absent.json()["error"]
    finally:
        await engine.dispose()
