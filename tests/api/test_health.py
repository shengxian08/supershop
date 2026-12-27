import asyncio
import json
from typing import cast

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ActorResolver,
    ApiDependencies,
    install_api_dependencies,
)
from ecommerce_agent.core.readiness import ReadinessProbe


class RecordingReadinessProbe:
    def __init__(self, outcome: bool | BaseException) -> None:
        self._outcome = outcome
        self.calls = 0

    async def check(self) -> bool:
        self.calls += 1
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome


class BlockingReadinessProbe:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.calls = 0

    async def check(self) -> bool:
        self.calls += 1
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def app_for(probe: ReadinessProbe) -> FastAPI:
    app = create_http_app(app_name="Health Test")
    install_api_dependencies(
        app,
        ApiDependencies(
            agent_chat_service=cast(AgentChatService, object()),
            actor_resolver=cast(ActorResolver, object()),
            readiness_probe=probe,
        ),
    )
    return app


def transport_for(
    app: FastAPI,
    *,
    raise_app_exceptions: bool = False,
) -> ASGITransport:
    return ASGITransport(
        app=app,
        raise_app_exceptions=raise_app_exceptions,
    )


@pytest.mark.asyncio
async def test_liveness_is_dependency_free_with_exact_success_body() -> None:
    app = create_http_app(app_name="Health Test")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_liveness_never_touches_installed_readiness_probe() -> None:
    probe = RecordingReadinessProbe(AssertionError("must not be called"))

    async with AsyncClient(
        transport=transport_for(app_for(probe)),
        base_url="http://test",
    ) as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert probe.calls == 0


@pytest.mark.parametrize(
    ("outcome", "expected_status", "expected_body"),
    (
        (True, 200, {"status": "ok"}),
        (False, 503, {"status": "unavailable"}),
    ),
)
@pytest.mark.asyncio
async def test_readiness_maps_one_probe_result_to_exact_contract(
    outcome: bool,
    expected_status: int,
    expected_body: dict[str, str],
) -> None:
    probe = RecordingReadinessProbe(outcome)

    async with AsyncClient(
        transport=transport_for(app_for(probe)),
        base_url="http://test",
    ) as client:
        response = await client.get("/health/ready")

    assert response.status_code == expected_status
    assert response.json() == expected_body
    assert probe.calls == 1


@pytest.mark.asyncio
async def test_readiness_without_installed_dependencies_fails_closed() -> None:
    app = create_http_app(app_name="Health Test")

    async with AsyncClient(
        transport=transport_for(app),
        base_url="http://test",
    ) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 500
    assert response.json() == {
        "status": "error",
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "The request could not be completed.",
        },
    }


@pytest.mark.asyncio
async def test_readiness_programmer_error_is_not_disguised_as_unavailable() -> None:
    probe = RecordingReadinessProbe(RuntimeError("private programming detail"))

    async with AsyncClient(
        transport=transport_for(app_for(probe)),
        base_url="http://test",
    ) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "private programming detail" not in response.text
    assert probe.calls == 1


@pytest.mark.asyncio
async def test_readiness_external_cancellation_propagates() -> None:
    probe = BlockingReadinessProbe()

    async with AsyncClient(
        transport=transport_for(app_for(probe), raise_app_exceptions=True),
        base_url="http://test",
    ) as client:
        request_task = asyncio.create_task(client.get("/health/ready"))
        await asyncio.wait_for(probe.started.wait(), timeout=1.0)
        request_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request_task

    assert probe.calls == 1


def test_readiness_openapi_documents_success_and_unavailable_schemas() -> None:
    operation = app_for(RecordingReadinessProbe(True)).openapi()["paths"][
        "/health/ready"
    ]["get"]

    assert set(operation["responses"]) >= {"200", "503"}
    success_schema = operation["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    unavailable_schema = operation["responses"]["503"]["content"][
        "application/json"
    ]["schema"]
    assert success_schema != unavailable_schema
    rendered = json.dumps(operation)
    assert "HealthOkResponse" in rendered
    assert "HealthUnavailableResponse" in rendered
    assert "PostgresReadinessProbe" not in rendered
