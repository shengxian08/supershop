"""Authenticated Streamable HTTP mount. Credentials never come from tool arguments."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ecommerce_agent.agent.application.task_gateway import TaskToolGateway
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.api.dependencies import _dependencies
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.infrastructure.mcp.tasks import CommerceMcpServer
from ecommerce_agent.security.authentication import AuthenticationError
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolExecutionResult,
)


@dataclass(frozen=True)
class _Trusted:
    gateway: TaskToolGateway
    context: ToolContext


_trusted: ContextVar[_Trusted] = ContextVar("commerce_mcp_verified_scope")


class _Gateway:
    def definitions(self, context: ToolContext | None = None) -> tuple[ToolDefinition, ...]:
        return _trusted.get().gateway.definitions(context)

    async def task_access_allowed(self, context: ToolContext) -> bool:
        return await _trusted.get().gateway.task_access_allowed(context)

    async def proposal_source_allowed(self, context: ToolContext, run_id: UUID) -> bool:
        return await _trusted.get().gateway.proposal_source_allowed(context, run_id)

    async def execute(
        self,
        request: ToolCallRequest,
        context: ToolContext,
        *,
        model_step: int | None = None,
    ) -> ToolExecutionResult:
        return await _trusted.get().gateway.execute(request, context, model_step=model_step)


class _Authenticated:
    def __init__(self, app: FastAPI, protocol: ASGIApp, mode: TaskMode) -> None:
        self.app, self.protocol, self.mode = app, protocol, mode

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.protocol(scope, receive, send)
            return
        request = Request({**scope, "app": self.app}, receive)
        deps = _dependencies(request)
        try:
            actor = await deps.actor_resolver.resolve(request)
        except (AuthenticationError, IdentityError):
            await JSONResponse(
                {"code": "AUTHENTICATION_REQUIRED"},
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return
        if deps.task_executor is None:
            await JSONResponse({"code": "UNAVAILABLE"}, status_code=503)(scope, receive, send)
            return
        context = ToolContext(actor=actor, trace_id=uuid4(), task_mode=self.mode)
        if not await deps.task_executor.task_access_allowed(context):
            await JSONResponse({"code": "TASK_ACCESS_DENIED"}, status_code=403)(
                scope, receive, send
            )
            return
        token = _trusted.set(_Trusted(deps.task_executor, context))
        try:
            await self.protocol(scope, receive, send)
        finally:
            _trusted.reset(token)


def install_task_mcp(app: FastAPI) -> FastAPI:
    gateway = _Gateway()

    async def scope_provider(ctx: object) -> ToolContext:
        return _trusted.get().context

    protocols = []
    for mode in ("shopping", "merchant_ops", "aftersales"):
        server = CommerceMcpServer(gateway, scope_provider, gateway.proposal_source_allowed)
        protocol = server.streamable_http_app(
            json_response=True, stateless_http=True, max_request_body_size=65536, host="127.0.0.1"
        )
        protocols.append(protocol)
        app.mount("/agent-mcp/" + mode, _Authenticated(app, protocol, mode))
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(original_lifespan(application))
            for protocol in protocols:
                await stack.enter_async_context(protocol.router.lifespan_context(protocol))
            yield

    app.router.lifespan_context = lifespan
    return app
