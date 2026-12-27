import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import cast
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import (
    AgentRunError,
    AgentRunErrorCode,
    AgentRunFailure,
    AgentRunResult,
    AgentRunSuccess,
)
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    BearerActorResolver,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError
from ecommerce_agent.tools.contracts import ToolContext

TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")
ACTOR = ActorContext(TENANT_ID, CUSTOMER_ID)


@dataclass(frozen=True, slots=True)
class RecordedRun:
    run_id: UUID
    user_message: str
    tool_context: ToolContext


class OutcomeRunner:
    def __init__(self, outcome: AgentRunResult | BaseException) -> None:
        self._outcome = outcome
        self.calls: list[RecordedRun] = []

    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        response_mode: str | None = None,
        task_mode: TaskMode | None = None,
    ) -> AgentRunResult:
        self.calls.append(RecordedRun(run_id, user_message, tool_context))
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome.model_copy(update={"run_id": run_id})


class AlwaysReadyProbe:
    async def check(self) -> bool:
        return True


def app_for(runner: OutcomeRunner) -> FastAPI:
    app = create_http_app(app_name="Agent Chat Test")
    install_api_dependencies(
        app,
        ApiDependencies(
            agent_chat_service=AgentChatService(runner),
            actor_resolver=StaticActorResolver(ACTOR),
            readiness_probe=AlwaysReadyProbe(),
        ),
    )
    return app


class RejectingTokenVerifier:
    async def verify(self, token: str) -> ActorContext:
        del token
        raise AuthenticationError()


def app_with_bearer_auth(runner: OutcomeRunner) -> FastAPI:
    app = create_http_app(app_name="Agent Chat Test")
    install_api_dependencies(
        app,
        ApiDependencies(
            agent_chat_service=AgentChatService(runner),
            actor_resolver=BearerActorResolver(RejectingTokenVerifier()),
            readiness_probe=AlwaysReadyProbe(),
        ),
    )
    return app


@asynccontextmanager
async def client_for(
    app: FastAPI,
    *,
    raise_app_exceptions: bool = False,
) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_success_uses_server_ids_actor_and_explicit_response() -> None:
    runner = OutcomeRunner(
        AgentRunSuccess(
            run_id=UUID("00000000-0000-0000-0000-000000000901"),
            answer="Order 10086 is in transit.",
            model_steps=2,
            tool_calls=1,
        )
    )

    async with client_for(app_for(runner)) as client:
        response = await client.post(
            "/agent/chat",
            json={"message": "  Where is order 10086?  "},
            headers={"X-Trace-ID": "caller-selected"},
        )

    assert response.status_code == 200
    body = response.json()
    response_run_id = UUID(body["run_id"])
    response_trace_id = UUID(response.headers["X-Trace-ID"])
    assert body == {
        "status": "success",
        "run_id": str(response_run_id),
        "answer": "Order 10086 is in transit.",
        "presentation": None,
        "model_steps": 2,
        "tool_calls": 1,
    }
    assert response.headers["X-Trace-ID"] != "caller-selected"
    assert isinstance(response_trace_id, UUID)
    assert runner.calls == [
        RecordedRun(
            run_id=response_run_id,
            user_message="Where is order 10086?",
            tool_context=ToolContext(
                actor=ACTOR,
                trace_id=response_trace_id,
                run_id=response_run_id,
            ),
        )
    ]


@pytest.mark.parametrize(
    ("code", "status"),
    (
        ("RUN_TIMEOUT", 504),
        ("MODEL_TIMEOUT", 504),
        ("MODEL_PROVIDER_FAILED", 502),
        ("MAX_STEPS_EXCEEDED", 502),
        ("MAX_TOOL_CALLS_EXCEEDED", 502),
        ("DUPLICATE_TOOL_CALL_ID", 502),
        ("DUPLICATE_TOOL_CALL", 502),
        ("INVALID_MODEL_RESPONSE", 502),
        ("MODEL_ANSWER_TOO_LARGE", 502),
    ),
)
@pytest.mark.asyncio
async def test_every_controlled_runtime_failure_has_explicit_http_mapping(
    code: AgentRunErrorCode,
    status: int,
) -> None:
    runner = OutcomeRunner(
        AgentRunFailure(
            run_id=UUID("00000000-0000-0000-0000-000000000901"),
            error=AgentRunError(
                code=code,
                message="Safe Runtime message.",
                retryable=code == "MODEL_TIMEOUT",
            ),
            model_steps=1,
            tool_calls=0,
        )
    )

    async with client_for(app_for(runner)) as client:
        response = await client.post("/agent/chat", json={"message": "message"})

    assert response.status_code == status
    assert response.json()["error"] == {
        "code": code,
        "message": "Safe Runtime message.",
        "retryable": code == "MODEL_TIMEOUT",
    }
    assert UUID(response.json()["run_id"]) == runner.calls[0].run_id


@pytest.mark.parametrize(
    "payload",
    (
        {"message": ""},
        {"message": "   "},
        {"message": "x" * 8_001},
        {"message": "private-value", "tenant_id": str(TENANT_ID)},
        {"message": "private-value", "customer_id": str(CUSTOMER_ID)},
        {"message": "private-value", "is_admin": True},
        {"message": "private-value", "run_id": str(UUID(int=1))},
    ),
)
@pytest.mark.asyncio
async def test_invalid_requests_are_sanitized_and_never_reach_runner(
    payload: dict[str, object],
) -> None:
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=UUID(int=1), answer="unused", model_steps=1, tool_calls=0)
    )

    async with client_for(app_for(runner)) as client:
        response = await client.post("/agent/chat", json=payload)

    assert response.status_code == 422
    assert UUID(response.headers["X-Trace-ID"])
    body_text = response.text
    assert body_text.count("Invalid value.") >= 1
    assert "private-value" not in body_text
    assert str(TENANT_ID) not in body_text
    assert str(CUSTOMER_ID) not in body_text
    assert "input" not in body_text.lower()
    assert runner.calls == []


@pytest.mark.asyncio
async def test_authentication_failure_is_a_fixed_401_without_token_or_library_detail(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.api")
    token_sentinel = "token-that-must-not-be-logged"
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=UUID(int=1), answer="unused", model_steps=1, tool_calls=0)
    )

    async with client_for(app_with_bearer_auth(runner)) as client:
        response = await client.post(
            "/agent/chat",
            json={"message": "private message"},
            headers={"Authorization": f"Bearer {token_sentinel}"},
        )

    assert response.status_code == 401
    assert response.json() == {
        "status": "error",
        "error": {
            "code": "AUTHENTICATION_REQUIRED",
            "message": "Authentication is required.",
        },
    }
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert runner.calls == []
    assert token_sentinel not in caplog.text
    assert "private message" not in caplog.text


@pytest.mark.asyncio
async def test_unexpected_exception_returns_sanitized_500_and_safe_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.api.error_mapping")
    runner = OutcomeRunner(RuntimeError("postgresql://user:secret@host/private"))

    async with client_for(app_for(runner)) as client:
        response = await client.post(
            "/agent/chat",
            json={"message": "do not log this private message"},
        )

    assert response.status_code == 500
    assert response.json() == {
        "status": "error",
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "The request could not be completed.",
        },
    }
    assert UUID(response.headers["X-Trace-ID"])
    record = caplog.records[-1]
    assert record.getMessage() == "agent_chat_failed"
    assert vars(record)["error_type"] == "RuntimeError"
    assert vars(record)["http_status"] == 500
    assert record.exc_info is None
    assert "postgresql://user:secret" not in caplog.text
    assert "do not log this private message" not in caplog.text


@pytest.mark.asyncio
async def test_unexpected_exception_is_consumed_with_raise_app_exceptions_enabled(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.api.error_mapping")
    runner = OutcomeRunner(RuntimeError("postgresql://user:secret@host/private"))

    async with client_for(app_for(runner), raise_app_exceptions=True) as client:
        response = await client.post(
            "/agent/chat",
            json={"message": "do not log this private message"},
        )

    assert response.status_code == 500
    assert response.json() == {
        "status": "error",
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "The request could not be completed.",
        },
    }
    assert UUID(response.headers["X-Trace-ID"])
    assert "postgresql://user:secret" not in caplog.text
    assert "do not log this private message" not in caplog.text


@pytest.mark.asyncio
async def test_success_logs_correlation_and_counts_without_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.api.routes.agent_chat")
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=UUID(int=1), answer="safe answer", model_steps=2, tool_calls=1)
    )

    async with client_for(app_for(runner)) as client:
        response = await client.post(
            "/agent/chat",
            json={"message": "private chat message"},
        )

    assert response.status_code == 200
    events = [record for record in caplog.records if record.name.endswith("agent_chat")]
    assert [record.getMessage() for record in events] == [
        "agent_chat_started",
        "agent_chat_completed",
    ]
    completed = events[-1]
    assert vars(completed)["trace_id"] == response.headers["X-Trace-ID"]
    assert vars(completed)["run_id"] == response.json()["run_id"]
    assert vars(completed)["tenant_id"] == str(TENANT_ID)
    assert vars(completed)["customer_id"] == str(CUSTOMER_ID)
    assert vars(completed)["http_status"] == 200
    assert vars(completed)["model_steps"] == 2
    assert vars(completed)["tool_calls"] == 1
    assert "private chat message" not in caplog.text


class BlockingRunner:
    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        response_mode: str | None = None,
        task_mode: TaskMode | None = None,
    ) -> AgentRunResult:
        del run_id, user_message, tool_context
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@pytest.mark.asyncio
async def test_external_cancellation_is_not_mapped_or_failure_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runner = BlockingRunner()
    app = create_http_app(app_name="Agent Chat Test")
    install_api_dependencies(
        app,
        ApiDependencies(
            agent_chat_service=AgentChatService(runner),
            actor_resolver=StaticActorResolver(ACTOR),
            readiness_probe=AlwaysReadyProbe(),
        ),
    )

    async with client_for(app, raise_app_exceptions=True) as client:
        request_task = asyncio.create_task(client.post("/agent/chat", json={"message": "message"}))
        await asyncio.wait_for(runner.started.wait(), timeout=0.1)
        request_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request_task

    assert "agent_chat_failed" not in caplog.text


def test_openapi_documents_distinct_success_and_error_models() -> None:
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=UUID(int=1), answer="answer", model_steps=1, tool_calls=0)
    )

    operation = app_for(runner).openapi()["paths"]["/agent/chat"]["post"]

    assert set(operation["responses"]) >= {"200", "401", "422", "500", "502", "504"}
    assert (
        operation["responses"]["200"]["content"]["application/json"]["schema"]
        != operation["responses"]["502"]["content"]["application/json"]["schema"]
    )


def test_http_factory_places_sanitizer_inside_trace_context() -> None:
    app = create_http_app(app_name="Agent Chat Test")

    middleware_classes = [cast(type[object], middleware.cls) for middleware in app.user_middleware]
    assert [middleware_class.__name__ for middleware_class in middleware_classes] == [
        "TraceContextMiddleware",
        "UnexpectedErrorSanitizingMiddleware",
        "CatalogBodyLimitMiddleware",
    ]
