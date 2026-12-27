from dataclasses import dataclass
from typing import Protocol, TypedDict
from uuid import UUID

from ecommerce_agent.agent.models.contracts import ConversationMessage
from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import AgentRunResult
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.models import RunView
from ecommerce_agent.tools.contracts import ToolContext


class ConversationRunner(Protocol):
    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        history: tuple[ConversationMessage, ...] = (),
        references: SessionReferences = EMPTY_REFERENCES,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        workflow: WorkflowPlan | None = None,
        workflow_goal: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        previous_recommendation: Presentation | None = None,
        recommendation_history: tuple[Presentation, ...] = (),
    ) -> AgentRunResult: ...


class LegacyConversationRunner(Protocol):
    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        history: tuple[ConversationMessage, ...] = (),
        references: SessionReferences = EMPTY_REFERENCES,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
    ) -> AgentRunResult: ...


class WorkflowReader(Protocol):
    async def get(self, actor: ActorContext, workflow_id: UUID) -> WorkflowPlan: ...


class SubmissionOptions(TypedDict, total=False):
    task_mode: TaskMode
    ui_context: UiContext
    reasoning_effort: ReasoningEffort


class ConversationInputError(ValueError):
    def __init__(self) -> None:
        super().__init__("Conversation text is invalid.")


@dataclass(frozen=True, slots=True)
class PersistentChatResult:
    run: RunView
    answer: str | None
    trace_id: UUID
    replayed: bool = False
    presentation: Presentation | None = None
