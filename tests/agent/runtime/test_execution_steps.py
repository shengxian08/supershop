import asyncio

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.execution.models import StepEvent
from ecommerce_agent.execution.observer import step_observer
from tests.agent.runtime.test_runtime import (
    CORRELATED_TOOL_CONTEXT,
    RUN_ID,
    WaitingProvider,
    model_call,
    runtime,
)
from tests.fakes.tools import StubTool

pytestmark = pytest.mark.asyncio


async def test_actual_steps_are_ordered_and_system_content_is_not_copied() -> None:
    events: list[StepEvent] = []

    async def record(event: StepEvent) -> None:
        events.append(event)

    token = step_observer.set(record)
    try:
        provider = ScriptedModelProvider(
            [model_call("PRIVATE_CALL"), ModelAnswer(content="PRIVATE_MODEL_ANSWER")]
        )
        await runtime(provider, StubTool("get_order_status")).run(
            run_id=RUN_ID, user_message="我的物流", tool_context=CORRELATED_TOOL_CONTEXT
        )
    finally:
        step_observer.reset(token)
    assert [(e.sequence, e.kind, e.status) for e in events] == [
        (1, "model", "running"),
        (1, "model", "succeeded"),
        (2, "tool", "running"),
        (2, "tool", "succeeded"),
        (3, "model", "running"),
        (3, "model", "succeeded"),
    ]
    serialized = "".join(e.model_dump_json() for e in events)
    assert (
        "Use only supplied tools" not in serialized
        and "PRIVATE_CALL" not in serialized
        and "PRIVATE_MODEL_ANSWER" not in serialized
    )
    assert events[2].display.input[0].key == "order_no"


async def test_begin_record_failure_prevents_provider_spending() -> None:
    provider = WaitingProvider()

    async def broken(event: StepEvent) -> None:
        raise OSError("PRIVATE_STORAGE_FAILURE")

    token = step_observer.set(broken)
    try:
        await runtime(provider).run(
            run_id=RUN_ID, user_message="hello", tool_context=CORRELATED_TOOL_CONTEXT
        )
    finally:
        step_observer.reset(token)
    assert not provider.started.is_set()


async def test_cancel_keeps_an_open_step_without_claiming_a_result() -> None:
    events: list[StepEvent] = []

    async def record(event: StepEvent) -> None:
        events.append(event)

    provider = WaitingProvider()
    token = step_observer.set(record)
    try:
        task = asyncio.create_task(
            runtime(provider).run(
                run_id=RUN_ID, user_message="hello", tool_context=CORRELATED_TOOL_CONTEXT
            )
        )
        await provider.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        step_observer.reset(token)
    assert len(events) == 1 and events[0].status == "running"


async def test_finish_record_failure_prevents_next_tool_invocation() -> None:
    calls = []

    async def broken(event: StepEvent) -> None:
        calls.append(event)
        if event.status == "succeeded":
            raise OSError("PRIVATE_STORAGE_FAILURE")

    token = step_observer.set(broken)
    try:
        await runtime(
            ScriptedModelProvider([model_call("call")]), StubTool("get_order_status")
        ).run(run_id=RUN_ID, user_message="hello", tool_context=CORRELATED_TOOL_CONTEXT)
    finally:
        step_observer.reset(token)
    assert len(calls) == 2 and all(e.kind == "model" for e in calls)


async def test_tool_failure_records_only_finite_error() -> None:
    from ecommerce_agent.execution.observer import tool_call
    from ecommerce_agent.tools.contracts import ToolError, ToolFailure

    events: list[StepEvent] = []

    async def record(event: StepEvent) -> None:
        events.append(event)

    call = model_call("private").request

    async def operation() -> ToolFailure:
        return ToolFailure(
            tool_call_id="private",
            tool_name=call.name,
            error=ToolError(code="TOOL_TIMEOUT", message="PRIVATE_EXCEPTION"),
        )

    token = step_observer.set(record)
    try:
        await tool_call(1, call, operation)
    finally:
        step_observer.reset(token)
    assert events[-1].status == "failed" and events[-1].error == "timeout"
    assert "PRIVATE_EXCEPTION" not in events[-1].model_dump_json()
