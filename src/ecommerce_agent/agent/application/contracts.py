from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict
from uuid import UUID

from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import AgentRunResult
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolContext


@dataclass(frozen=True, slots=True)
class RequestContext:
    trace_id: UUID
    run_id: UUID
    actor: ActorContext


type AgentChatErrorCode = Literal[
    "RUN_TIMEOUT",
    "MODEL_TIMEOUT",
    "MODEL_PROVIDER_FAILED",
    "MAX_STEPS_EXCEEDED",
    "MAX_TOOL_CALLS_EXCEEDED",
    "DUPLICATE_TOOL_CALL_ID",
    "DUPLICATE_TOOL_CALL",
    "TASK_ACCESS_DENIED",
    "INVALID_MODEL_RESPONSE",
    "MODEL_ANSWER_TOO_LARGE",
]


@dataclass(frozen=True, slots=True)
class AgentChatError:
    code: AgentChatErrorCode
    message: str
    retryable: bool


@dataclass(frozen=True, slots=True)
class AgentChatSuccess:
    run_id: UUID
    answer: str
    model_steps: int
    tool_calls: int
    presentation: Presentation | None = None
    workflow: WorkflowPlan | None = None


@dataclass(frozen=True, slots=True)
class AgentChatFailure:
    run_id: UUID
    error: AgentChatError
    model_steps: int
    tool_calls: int
    workflow: WorkflowPlan | None = None


type AgentChatResult = AgentChatSuccess | AgentChatFailure


class AgentRunner(Protocol):
    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        workflow: WorkflowPlan | None = None,
        workflow_goal: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        previous_recommendation: Presentation | None = None,
        recommendation_history: tuple[Presentation, ...] = (),
    ) -> AgentRunResult: ...


class LegacyAgentRunner(Protocol):
    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
    ) -> AgentRunResult: ...


class InteractionOptions(TypedDict, total=False):
    ui_context: UiContext
    workflow: WorkflowPlan
    workflow_goal: str


class ReasoningOptions(TypedDict, total=False):
    reasoning_effort: ReasoningEffort


class RecommendationMemoryOptions(TypedDict, total=False):
    previous_recommendation: Presentation
    recommendation_history: tuple[Presentation, ...]
