from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import SessionOwner
from tests.agent.application.test_persistent_service import RecordingRunner, RecordingStore
from tests.api.test_app import AlwaysReadyProbe


def page_app(store: RecordingStore | None = None) -> FastAPI:
    store = store or RecordingStore()
    runner = RecordingRunner(store)
    app = create_http_app(app_name="read-pages")
    install_api_dependencies(
        app,
        ApiDependencies(
            AgentChatService(runner),
            StaticActorResolver(ActorContext(uuid4(), uuid4(), "verified-subject")),
            AlwaysReadyProbe(),
            persistent_chat_service=PersistentAgentChatService(runner, store),
        ),
    )
    return app


class DeletingStore(RecordingStore):
    def __init__(self) -> None:
        super().__init__()
        self.deleted: tuple[SessionOwner, UUID] | None = None
        self.failure: SessionStoreErrorCode | None = None

    async def delete_session(self, owner: SessionOwner, session_id: UUID) -> None:
        if self.failure is not None:
            raise SessionStoreError(self.failure)
        self.deleted = owner, session_id


@pytest.mark.asyncio
async def test_delete_session_is_owner_scoped_and_returns_uncacheable_204() -> None:
    store = DeletingStore()
    session_id = uuid4()
    async with AsyncClient(
        transport=ASGITransport(page_app(store)), base_url="http://test"
    ) as client:
        response = await client.delete(f"/agent/sessions/{session_id}")
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert store.deleted is not None
    assert store.deleted[1] == session_id
    assert store.deleted[0].subject == "verified-subject"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status"),
    [(SessionStoreErrorCode.SESSION_NOT_FOUND, 404), (SessionStoreErrorCode.SESSION_BUSY, 409)],
)
async def test_delete_session_reports_safe_errors(
    failure: SessionStoreErrorCode, status: int
) -> None:
    store = DeletingStore()
    store.failure = failure
    async with AsyncClient(
        transport=ASGITransport(page_app(store)), base_url="http://test"
    ) as client:
        response = await client.delete(f"/agent/sessions/{uuid4()}")
    assert response.status_code == status
    assert response.json()["error"]["code"] == failure.value
    assert response.headers["cache-control"] == "no-store"
    assert store.deleted is None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/agent/sessions", f"/agent/sessions/{uuid4()}/turns"])
@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=51",
        "limit=true",
        "limit=1.0",
        "limit=1e1",
        "limit=%2B1",
        "limit=%202",
        "limit=",
        "cursor=private-secret!",
        "cursor=" + "x" * 257,
        "cursor=",
    ],
)
async def test_page_inputs_return_fixed_safe_422_without_reflecting_input(
    path: str,
    query: str,
) -> None:
    async with AsyncClient(transport=ASGITransport(page_app()), base_url="http://test") as client:
        response = await client.get(f"{path}?{query}")
    assert response.status_code == 422
    assert response.json() == {
        "status": "error",
        "error": {
            "code": "INVALID_REQUEST",
            "message": "Request validation failed.",
            "issues": [{"path": ["query"], "code": "invalid", "message": "Invalid value."}],
        },
    }
    assert response.headers["cache-control"] == "no-store"
    assert "private-secret" not in response.text


@pytest.mark.asyncio
async def test_new_list_route_is_documented_without_changing_old_contracts() -> None:
    async with AsyncClient(transport=ASGITransport(page_app()), base_url="http://test") as client:
        schema = (await client.get("/openapi.json")).json()
    paths = schema["paths"]
    assert "/agent/sessions" in paths
    assert "/agent/sessions/{session_id}/turns" in paths
    assert "/agent/sessions/{session_id}" in paths
    assert "/agent/sessions/{session_id}/runs" in paths
    for path in ("/agent/sessions", "/agent/sessions/{session_id}/turns"):
        assert {"200", "401", "404", "422", "503"} <= set(paths[path]["get"]["responses"])


@pytest.mark.asyncio
async def test_malformed_turn_session_id_is_safe_uncacheable_422() -> None:
    async with AsyncClient(transport=ASGITransport(page_app()), base_url="http://test") as client:
        response = await client.get("/agent/sessions/private-invalid-uuid/turns")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert "private-invalid" not in response.text
    assert response.headers["cache-control"] == "no-store"
