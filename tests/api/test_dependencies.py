from uuid import UUID

import pytest
from fastapi import FastAPI
from starlette.requests import Request

import ecommerce_agent.api.dependencies as api_dependencies
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import AgentRunResult
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    clear_api_dependencies,
    get_actor_resolver,
    get_agent_chat_service,
    install_api_dependencies,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError
from ecommerce_agent.tools.contracts import ToolContext

TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")
ACTOR = ActorContext(TENANT_ID, CUSTOMER_ID)


class NeverCalledRunner:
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
        raise AssertionError("Runner must not be called by an app-state accessor.")


class ConstantReadinessProbe:
    async def check(self) -> bool:
        return True


def make_request(app: FastAPI, headers: list[tuple[bytes, bytes]] | None = None) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/agent/chat",
            "headers": headers or [],
            "app": app,
        }
    )


@pytest.mark.asyncio
async def test_static_actor_resolver_ignores_caller_selected_headers() -> None:
    resolver = StaticActorResolver(ACTOR)
    request = make_request(
        FastAPI(),
        [
            (b"x-tenant-id", b"attacker-tenant"),
            (b"x-customer-id", b"attacker-customer"),
        ],
    )

    assert await resolver.resolve(request) == ACTOR


class RecordingTokenVerifier:
    def __init__(self, actor: ActorContext = ACTOR) -> None:
        self.actor = actor
        self.tokens: list[str] = []

    async def verify(self, token: str) -> ActorContext:
        self.tokens.append(token)
        return self.actor


@pytest.mark.asyncio
async def test_bearer_actor_resolver_only_passes_a_bounded_bearer_token_to_port() -> None:
    verifier = RecordingTokenVerifier()
    resolver = api_dependencies.BearerActorResolver(verifier)
    request = make_request(
        FastAPI(),
        [(b"authorization", b"Bearer signed-token")],
    )

    assert await resolver.resolve(request) == ACTOR
    assert verifier.tokens == ["signed-token"]


@pytest.mark.parametrize(
    "header",
    (
        None,
        b"Basic abc",
        b"Bearer",
        b"Bearer ",
        b"Bearer a b",
        b"bearer signed-token",
        b"Bearer " + b"x" * (16 * 1024 + 1),
    ),
)
@pytest.mark.asyncio
async def test_bearer_actor_resolver_rejects_missing_or_malformed_header_without_calling_port(
    header: bytes | None,
) -> None:
    verifier = RecordingTokenVerifier()
    resolver = api_dependencies.BearerActorResolver(verifier)
    headers = [] if header is None else [(b"authorization", header)]

    with pytest.raises(AuthenticationError):
        await resolver.resolve(make_request(FastAPI(), headers))

    assert verifier.tokens == []


def test_typed_dependencies_are_installed_retrieved_and_cleared() -> None:
    app = FastAPI()
    service = AgentChatService(NeverCalledRunner())
    resolver = StaticActorResolver(ACTOR)
    readiness_probe = ConstantReadinessProbe()
    dependencies = ApiDependencies(
        agent_chat_service=service,
        actor_resolver=resolver,
        readiness_probe=readiness_probe,
    )
    request = make_request(app)

    install_api_dependencies(app, dependencies)

    assert get_agent_chat_service(request) is service
    assert get_actor_resolver(request) is resolver
    assert api_dependencies.get_readiness_probe(request) is readiness_probe

    clear_api_dependencies(app)
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request)
