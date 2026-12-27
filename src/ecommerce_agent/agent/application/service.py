from typing import assert_never, cast

from ecommerce_agent.agent.application.contracts import (
    AgentChatError,
    AgentChatErrorCode,
    AgentChatFailure,
    AgentChatResult,
    AgentChatSuccess,
    AgentRunner,
    InteractionOptions,
    LegacyAgentRunner,
    ReasoningOptions,
    RequestContext,
)
from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.tasks import TaskMode, TaskOptions
from ecommerce_agent.agent.runtime.contracts import (
    AgentRunErrorCode,
    AgentRunFailure,
    AgentRunSuccess,
)
from ecommerce_agent.tools.contracts import ToolContext


def _map_error_code(code: AgentRunErrorCode) -> AgentChatErrorCode:
    match code:
        case "TASK_ACCESS_DENIED":
            return "TASK_ACCESS_DENIED"
        case "RUN_TIMEOUT":
            return "RUN_TIMEOUT"
        case "MODEL_TIMEOUT":
            return "MODEL_TIMEOUT"
        case "MODEL_PROVIDER_FAILED":
            return "MODEL_PROVIDER_FAILED"
        case "MAX_STEPS_EXCEEDED":
            return "MAX_STEPS_EXCEEDED"
        case "MAX_TOOL_CALLS_EXCEEDED":
            return "MAX_TOOL_CALLS_EXCEEDED"
        case "DUPLICATE_TOOL_CALL_ID":
            return "DUPLICATE_TOOL_CALL_ID"
        case "DUPLICATE_TOOL_CALL":
            return "DUPLICATE_TOOL_CALL"
        case "INVALID_MODEL_RESPONSE":
            return "INVALID_MODEL_RESPONSE"
        case "MODEL_ANSWER_TOO_LARGE":
            return "MODEL_ANSWER_TOO_LARGE"
    assert_never(code)


class AgentChatService:
    def __init__(self, runner: AgentRunner | LegacyAgentRunner) -> None:
        self._runner = runner

    async def chat(
        self,
        *,
        context: RequestContext,
        message: str,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        workflow: WorkflowPlan | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> AgentChatResult:
        task_options: TaskOptions = {"task_mode": task_mode} if task_mode else {}
        interaction_options: InteractionOptions = {}
        reasoning_options: ReasoningOptions = {}
        if reasoning_effort is not None:
            reasoning_options["reasoning_effort"] = reasoning_effort
        if ui_context is not None:
            interaction_options["ui_context"] = ui_context
        if workflow is not None:
            interaction_options["workflow"] = workflow
        result = await cast(AgentRunner, self._runner).run(
            run_id=context.run_id,
            user_message=message,
            response_mode=response_mode,
            **task_options,
            **interaction_options,
            **reasoning_options,
            tool_context=ToolContext(
                actor=context.actor,
                trace_id=context.trace_id,
                run_id=context.run_id,
            ),
        )
        if isinstance(result, AgentRunSuccess):
            return AgentChatSuccess(
                run_id=result.run_id,
                answer=result.answer,
                presentation=result.presentation,
                model_steps=result.model_steps,
                tool_calls=result.tool_calls,
                workflow=getattr(result, "workflow", None),
            )
        if isinstance(result, AgentRunFailure):
            return AgentChatFailure(
                run_id=result.run_id,
                error=AgentChatError(
                    code=_map_error_code(result.error.code),
                    message=result.error.message,
                    retryable=result.error.retryable,
                ),
                model_steps=result.model_steps,
                tool_calls=result.tool_calls,
                workflow=getattr(result, "workflow", None),
            )
        assert_never(result)
