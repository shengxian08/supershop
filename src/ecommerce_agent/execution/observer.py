"""Task-local step observation, independent of transport and the generic executor."""

import asyncio
from collections.abc import Awaitable, Callable
from time import perf_counter

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
)
from ecommerce_agent.agent.models.dialogue import TurnIntent
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.execution.context import step_observer as step_observer
from ecommerce_agent.execution.models import DisplayField, DisplayRecord, StepDisplay, StepEvent
from ecommerce_agent.execution.projection import safe_tool, tool_error, tool_input, tool_output
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolExecutionResult, ToolFailure


def _duration(start: float) -> int:
    return min(86_400_000, max(0, round((perf_counter() - start) * 1000)))


async def model_call(
    step: int,
    request: ModelRequest,
    user_message: str,
    operation: Callable[[], Awaitable[ModelResponse]],
    *,
    metadata: tuple[DisplayField, ...] = (),
    result_metadata: Callable[[ModelResponse], tuple[DisplayField, ...]] | None = None,
) -> ModelResponse:
    callback = step_observer.get()
    if callback is None:
        response = await operation()
        if result_metadata is not None:
            result_metadata(response)
        return response
    values: tuple[DisplayField, ...] = (
        DisplayField(key="history_messages", value=len(request.messages)),
        DisplayField(key="available_tools", value=len(request.tools)),
        *metadata,
    )
    if step == 1:
        values = (
            DisplayField(
                key="user_message",
                value=user_message[:1999] + "…" if len(user_message) > 2000 else user_message,
            ),
            *values,
        )
    display = StepDisplay(input=values, truncated=step == 1 and len(user_message) > 2000)
    event = StepEvent(
        sequence=step * 2 - 1, model_step=step, kind="model", status="running", display=display
    )
    await callback(event)
    started = perf_counter()
    try:
        response = await operation()
    except asyncio.CancelledError:
        raise
    except Exception as error:
        category = (
            "timeout"
            if isinstance(error, TimeoutError)
            else "unavailable"
            if isinstance(error, ModelProviderError)
            else "failed"
        )
        await callback(
            event.model_copy(
                update={"status": "failed", "duration_ms": _duration(started), "error": category}
            )
        )
        raise
    valid = isinstance(response, (ModelAnswer, ModelToolCall))
    result_type = (
        "answer" if isinstance(response, ModelAnswer) else "tool_request" if valid else "invalid"
    )
    output_fields = (
        DisplayField(key="response_type", value=result_type),
        *(result_metadata(response) if result_metadata is not None else ()),
    )
    await callback(
        event.model_copy(
            update={
                "status": "succeeded" if valid else "failed",
                "duration_ms": _duration(started),
                "error": None if valid else "invalid_result",
                "display": display.model_copy(
                    update={
                        "output": (DisplayRecord(fields=output_fields),)
                    }
                ),
            }
        )
    )
    return response


async def tool_call(
    step: int,
    request: ToolCallRequest,
    operation: Callable[[], Awaitable[ToolExecutionResult]],
    *,
    intent: TurnIntent | None = None,
    query_reused: bool = False,
) -> ToolExecutionResult:
    callback = step_observer.get()
    if callback is None:
        return await operation()
    decision_fields = (
        (
            DisplayField(key="intent", value=intent),
            DisplayField(key="query_reused", value=query_reused),
        )
        if intent is not None
        else ()
    )
    display = tool_input(request)
    display = display.model_copy(update={"input": (*display.input, *decision_fields)})
    event = StepEvent(
        sequence=step * 2,
        model_step=step,
        kind="tool",
        tool_name=safe_tool(request.name),
        status="running",
        display=display,
    )
    await callback(event)
    started = perf_counter()
    try:
        result = await operation()
    except asyncio.CancelledError:
        raise
    except Exception:
        await callback(
            event.model_copy(
                update={"status": "failed", "duration_ms": _duration(started), "error": "failed"}
            )
        )
        raise
    failed = isinstance(result, ToolFailure)
    await callback(
        event.model_copy(
            update={
                "status": "failed" if failed else "succeeded",
                "duration_ms": _duration(started),
                "error": tool_error(result.error.code) if isinstance(result, ToolFailure) else None,
                "display": tool_output(request, result).model_copy(
                    update={"input": (*tool_output(request, result).input, *decision_fields)}
                ),
            }
        )
    )
    return result
