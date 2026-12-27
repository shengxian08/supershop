import asyncio
from uuid import UUID

import pytest
from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

from ecommerce_agent.api.middleware.request_context import (
    TraceContextMiddleware,
    request_log_fields,
    request_telemetry,
    set_request_actor,
    set_request_run_id,
)
from ecommerce_agent.api.middleware.unexpected_error import (
    UnexpectedErrorSanitizingMiddleware,
)
from ecommerce_agent.security.actor import ActorContext

TRACE_ID = UUID("00000000-0000-0000-0000-000000000801")
RUN_ID = UUID("00000000-0000-0000-0000-000000000901")
TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")


def http_scope() -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/agent/chat",
        "raw_path": b"/agent/chat",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"x-trace-id", b"caller-selected")],
        "server": ("test", 80),
        "client": ("client", 123),
        "state": {},
    }


async def unused_receive() -> Message:
    return {"type": "http.disconnect"}


async def unused_send(message: Message) -> None:
    del message


@pytest.mark.asyncio
async def test_trace_middleware_generates_context_and_replaces_incoming_header() -> None:
    clock_values = iter((10.0, 10.125))
    observed: dict[str, object] = {}

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        del receive
        request = Request(scope)
        telemetry = request_telemetry(request)
        set_request_run_id(request, RUN_ID)
        set_request_actor(request, ActorContext(TENANT_ID, CUSTOMER_ID))
        observed.update(request_log_fields(request))
        assert telemetry.trace_id == TRACE_ID
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"x-trace-id", b"app-selected-one"),
                    (b"x-trace-id", b"app-selected-two"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    sent: list[Message] = []

    async def capture(message: Message) -> None:
        sent.append(message)

    middleware = TraceContextMiddleware(
        app,
        id_factory=lambda: TRACE_ID,
        clock=lambda: next(clock_values),
    )
    await middleware(http_scope(), unused_receive, capture)

    start = sent[0]
    assert start["type"] == "http.response.start"
    assert start["headers"] == [(b"x-trace-id", str(TRACE_ID).encode("ascii"))]
    assert observed == {
        "trace_id": str(TRACE_ID),
        "run_id": str(RUN_ID),
        "tenant_id": str(TENANT_ID),
        "customer_id": str(CUSTOMER_ID),
        "http_method": "POST",
        "http_path": "/agent/chat",
        "duration_ms": 125.0,
    }


@pytest.mark.asyncio
async def test_trace_middleware_does_not_swallow_external_cancellation() -> None:
    started = asyncio.Event()

    async def blocking_app(scope: Scope, receive: Receive, send: Send) -> None:
        del scope, receive, send
        started.set()
        await asyncio.Event().wait()

    middleware = TraceContextMiddleware(blocking_app)
    task = asyncio.create_task(middleware(http_scope(), unused_receive, unused_send))
    await asyncio.wait_for(started.wait(), timeout=0.1)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_unexpected_error_middleware_reraises_after_response_start() -> None:
    async def response_then_fail(scope: Scope, receive: Receive, send: Send) -> None:
        del scope, receive
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [],
            }
        )
        raise RuntimeError("response has already started")

    sent: list[Message] = []

    async def capture(message: Message) -> None:
        sent.append(message)

    middleware = UnexpectedErrorSanitizingMiddleware(response_then_fail)

    with pytest.raises(RuntimeError, match="response has already started"):
        await middleware(http_scope(), unused_receive, capture)

    assert sent == [
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [],
        }
    ]
