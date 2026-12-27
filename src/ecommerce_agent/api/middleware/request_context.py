from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from time import perf_counter
from typing import cast
from uuid import UUID, uuid4

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ecommerce_agent.api.dependencies import telemetry_for_app
from ecommerce_agent.observability.telemetry import SpanMetadata, SpanName
from ecommerce_agent.security.actor import ActorContext

_STATE_KEY = "ecommerce_agent_request_telemetry"


@dataclass(slots=True)
class RequestTelemetry:
    trace_id: UUID
    started_at: float
    clock: Callable[[], float] = field(repr=False)
    run_id: UUID | None = None
    tenant_id: UUID | None = None
    customer_id: UUID | None = None
    session_id: UUID | None = None
    production_safe: bool = False


class TraceContextMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        id_factory: Callable[[], UUID] = uuid4,
        clock: Callable[[], float] = perf_counter,
        production_safe: bool = False,
    ) -> None:
        self._app = app
        self._id_factory = id_factory
        self._clock = clock
        self._production_safe = production_safe

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        state = cast(dict[str, object], scope.setdefault("state", {}))
        telemetry = RequestTelemetry(
            trace_id=self._id_factory(),
            started_at=self._clock(),
            clock=self._clock,
            production_safe=self._production_safe,
        )
        state[_STATE_KEY] = telemetry
        port = telemetry_for_app(scope.get("app"))
        values = Request(scope).headers.getlist("traceparent")
        span_context = (
            port.span(SpanName.HTTP_REQUEST, traceparent=values[0] if len(values) == 1 else None)
            if port is not None else nullcontext(None)
        )

        async def send_with_trace(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Trace-ID"] = str(telemetry.trace_id)
                if scope.get("path", "").startswith(("/commerce/", "/auth/", "/storefront/")) or (
                    self._production_safe and scope.get("path", "").startswith("/agent/")
                ):
                    headers["Cache-Control"] = "no-store"
                if scope.get("path", "").startswith("/auth/"):
                    headers["Referrer-Policy"] = "no-referrer"
                if span is not None:
                    status = message["status"]
                    span.set_metadata(SpanMetadata(
                        run_id=telemetry.run_id, session_id=telemetry.session_id,
                        http_status=status, status="ok" if status < 400 else "error",
                    ))
                    if status == 401 and port is not None:
                        port.record_auth_failure()
            await send(message)

        with span_context as span:
            if span is not None:
                telemetry.trace_id = span.trace_id
            await self._app(scope, receive, send_with_trace)


def request_telemetry(request: Request) -> RequestTelemetry:
    value = getattr(request.state, _STATE_KEY, None)
    if not isinstance(value, RequestTelemetry):
        raise RuntimeError("Request telemetry is not initialized")
    return value


def set_request_run_id(request: Request, run_id: UUID) -> None:
    request_telemetry(request).run_id = run_id


def set_request_actor(request: Request, actor: ActorContext) -> None:
    telemetry = request_telemetry(request)
    telemetry.tenant_id = actor.tenant_id
    telemetry.customer_id = actor.customer_id


def set_request_session_id(request: Request, session_id: UUID) -> None:
    request_telemetry(request).session_id = session_id


def request_log_fields(request: Request) -> dict[str, object]:
    telemetry = request_telemetry(request)
    fields: dict[str, object] = {
        "trace_id": str(telemetry.trace_id),
        "http_method": request.method,
        "duration_ms": round(
            max(0.0, telemetry.clock() - telemetry.started_at) * 1_000,
            3,
        ),
    }
    if not telemetry.production_safe:
        fields["http_path"] = request.url.path
    if telemetry.run_id is not None:
        fields["run_id"] = str(telemetry.run_id)
    if telemetry.session_id is not None:
        fields["session_id"] = str(telemetry.session_id)
    if telemetry.tenant_id is not None and not telemetry.production_safe:
        fields["tenant_id"] = str(telemetry.tenant_id)
    if telemetry.customer_id is not None and not telemetry.production_safe:
        fields["customer_id"] = str(telemetry.customer_id)
    return fields


def trace_response_headers(request: Request) -> dict[str, str]:
    return {"X-Trace-ID": str(request_telemetry(request).trace_id)}
