import asyncio

import pytest

from ecommerce_agent.execution.trace import TraceObservation, trace_observer, traced


@pytest.mark.asyncio
async def test_nested_real_calls_have_matching_spans_and_safe_data() -> None:
    events: list[TraceObservation] = []

    async def collect(event: TraceObservation) -> None:
        events.append(event)

    @traced("db", "read data")
    async def read(message: str) -> tuple[str, ...]:
        return (message,)

    @traced("runtime", "outer call", inputs=("message",))
    async def outer(message: str, api_key: str) -> tuple[str, ...]:
        return await read(message)

    token = trace_observer.set(collect)
    try:
        assert await outer("hello", "SECRET_NEVER_COPY") == ("hello",)
    finally:
        trace_observer.reset(token)
    assert [(event.node, event.phase) for event in events] == [
        ("runtime", "enter"),
        ("db", "enter"),
        ("db", "exit"),
        ("runtime", "exit"),
    ]
    assert events[1].parent_id == events[0].span_id
    assert events[1].span_id == events[2].span_id
    assert events[3].duration_ms is not None
    assert events[0].data["message"] == "hello"
    assert "SECRET_NEVER_COPY" not in "".join(event.model_dump_json() for event in events)


@pytest.mark.asyncio
async def test_failure_and_cancel_preserve_original_exception() -> None:
    events: list[TraceObservation] = []

    async def collect(event: TraceObservation) -> None:
        events.append(event)

    @traced("tools", "failed operation")
    async def fail() -> None:
        raise ValueError("secret details")

    @traced("worker", "cancelled operation")
    async def cancel() -> None:
        raise asyncio.CancelledError

    token = trace_observer.set(collect)
    try:
        with pytest.raises(ValueError, match="secret details"):
            await fail()
        with pytest.raises(asyncio.CancelledError):
            await cancel()
    finally:
        trace_observer.reset(token)
    assert events[1].phase == "error"
    assert events[1].data == {"error_type": "ValueError"}
    assert events[-1].phase == "cancelled"
    assert "secret details" not in "".join(event.model_dump_json() for event in events)


@pytest.mark.asyncio
async def test_disabled_tracing_does_not_change_return_value() -> None:
    @traced("business", "operation")
    async def operation() -> int:
        return 42

    assert await operation() == 42
