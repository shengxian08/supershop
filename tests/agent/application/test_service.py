import asyncio
from dataclasses import FrozenInstanceError, dataclass
from uuid import UUID

import pytest

from ecommerce_agent.agent.application.contracts import (
    AgentChatFailure,
    AgentChatSuccess,
    RequestContext,
)
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import (
    AgentRunError,
    AgentRunErrorCode,
    AgentRunFailure,
    AgentRunResult,
    AgentRunSuccess,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolContext

TRACE_ID = UUID("00000000-0000-0000-0000-000000000801")
RUN_ID = UUID("00000000-0000-0000-0000-000000000901")
TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")
CONTEXT = RequestContext(
    trace_id=TRACE_ID,
    run_id=RUN_ID,
    actor=ActorContext(TENANT_ID, CUSTOMER_ID),
)

ALL_ERROR_CODES: tuple[AgentRunErrorCode, ...] = (
    "RUN_TIMEOUT",
    "MODEL_TIMEOUT",
    "MODEL_PROVIDER_FAILED",
    "MAX_STEPS_EXCEEDED",
    "MAX_TOOL_CALLS_EXCEEDED",
    "DUPLICATE_TOOL_CALL_ID",
    "DUPLICATE_TOOL_CALL",
    "INVALID_MODEL_RESPONSE",
    "MODEL_ANSWER_TOO_LARGE",
)


@dataclass(frozen=True, slots=True)
class RecordedRun:
    run_id: UUID
    user_message: str
    tool_context: ToolContext


class RecordingRunner:
    def __init__(
        self,
        outcome: AgentRunResult | BaseException,
    ) -> None:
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


def test_request_context_is_frozen_and_server_typed() -> None:
    assert CONTEXT.trace_id == TRACE_ID
    assert CONTEXT.run_id == RUN_ID
    assert CONTEXT.actor == ActorContext(TENANT_ID, CUSTOMER_ID)

    with pytest.raises(FrozenInstanceError):
        CONTEXT.run_id = UUID(int=0)  # type: ignore[misc]


def test_actor_only_tool_context_remains_compatible() -> None:
    context = ToolContext(actor=ActorContext(TENANT_ID, CUSTOMER_ID))

    assert context.actor == ActorContext(TENANT_ID, CUSTOMER_ID)
    assert context.trace_id is None
    assert context.run_id is None


@pytest.mark.asyncio
async def test_success_uses_trusted_context_and_maps_runtime_result() -> None:
    runner = RecordingRunner(
        AgentRunSuccess(
            run_id=RUN_ID,
            answer="Order 10086 is in transit.",
            model_steps=2,
            tool_calls=1,
        )
    )
    service = AgentChatService(runner)

    result = await service.chat(context=CONTEXT, message="Where is order 10086?")

    assert result == AgentChatSuccess(
        run_id=RUN_ID,
        answer="Order 10086 is in transit.",
        model_steps=2,
        tool_calls=1,
    )
    assert runner.calls == [
        RecordedRun(
            run_id=RUN_ID,
            user_message="Where is order 10086?",
            tool_context=ToolContext(
                actor=ActorContext(TENANT_ID, CUSTOMER_ID),
                trace_id=TRACE_ID,
                run_id=RUN_ID,
            ),
        )
    ]


@pytest.mark.parametrize("code", ALL_ERROR_CODES)
@pytest.mark.asyncio
async def test_every_runtime_error_code_maps_to_application_failure(
    code: AgentRunErrorCode,
) -> None:
    runtime_failure = AgentRunFailure(
        run_id=RUN_ID,
        error=AgentRunError(
            code=code,
            message="Safe Runtime message.",
            retryable=code == "MODEL_TIMEOUT",
        ),
        model_steps=1,
        tool_calls=0,
    )

    result = await AgentChatService(RecordingRunner(runtime_failure)).chat(
        context=CONTEXT,
        message="message",
    )

    assert isinstance(result, AgentChatFailure)
    assert result.run_id == RUN_ID
    assert result.error.code == code
    assert result.error.message == "Safe Runtime message."
    assert result.error.retryable is (code == "MODEL_TIMEOUT")
    assert result.model_steps == 1
    assert result.tool_calls == 0


@pytest.mark.asyncio
async def test_unexpected_runner_exception_propagates() -> None:
    service = AgentChatService(RecordingRunner(RuntimeError("sensitive failure")))

    with pytest.raises(RuntimeError, match="sensitive failure"):
        await service.chat(context=CONTEXT, message="message")


@pytest.mark.asyncio
async def test_external_cancellation_propagates() -> None:
    service = AgentChatService(RecordingRunner(asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        await service.chat(context=CONTEXT, message="message")


def test_agent_runtime_structurally_satisfies_agent_runner() -> None:
    from ecommerce_agent.agent.application.contracts import AgentRunner
    from ecommerce_agent.agent.runtime.runtime import AgentRuntime

    runtime_type: type[AgentRunner] = AgentRuntime
    assert runtime_type is AgentRuntime
