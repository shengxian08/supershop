from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.sessions.content import CompletedTextPair
from ecommerce_agent.sessions.progress import SafeToolName, Stage


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class SessionStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"


class FailureCategory(StrEnum):
    RUN_TIMEOUT = "RUN_TIMEOUT"
    MODEL_TIMEOUT = "MODEL_TIMEOUT"
    MODEL_PROVIDER_FAILED = "MODEL_PROVIDER_FAILED"
    MAX_STEPS_EXCEEDED = "MAX_STEPS_EXCEEDED"
    MAX_TOOL_CALLS_EXCEEDED = "MAX_TOOL_CALLS_EXCEEDED"
    DUPLICATE_TOOL_CALL_ID = "DUPLICATE_TOOL_CALL_ID"
    DUPLICATE_TOOL_CALL = "DUPLICATE_TOOL_CALL"
    TASK_ACCESS_DENIED = "TASK_ACCESS_DENIED"
    INVALID_MODEL_RESPONSE = "INVALID_MODEL_RESPONSE"
    MODEL_ANSWER_TOO_LARGE = "MODEL_ANSWER_TOO_LARGE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    INTERRUPTED = "INTERRUPTED"


def _is_uuid(value: object) -> bool:
    return isinstance(value, UUID)


def _valid_subject(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 256 and bool(value.strip())


@dataclass(frozen=True, slots=True)
class SessionOwner:
    tenant_id: UUID
    customer_id: UUID
    subject: str

    def __post_init__(self) -> None:
        if (
            not _is_uuid(self.tenant_id)
            or not _is_uuid(self.customer_id)
            or not _valid_subject(self.subject)
        ):
            raise ValueError("Invalid session owner")


@dataclass(frozen=True, slots=True)
class BeginRunCommand:
    owner: SessionOwner
    proposed_run_id: UUID
    trace_id: UUID
    client_request_id: UUID
    session_id: UUID | None
    request_fingerprint: str
    durable_message: str | None = None
    response_mode: ResponseMode | None = None
    task_mode: TaskMode | None = None
    auto_task_mode: bool = False
    routing_message: str | None = None
    ui_context: UiContext | None = None
    reasoning_effort: ReasoningEffort | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.owner, SessionOwner)
            or not all(
                _is_uuid(value)
                for value in (self.proposed_run_id, self.trace_id, self.client_request_id)
            )
            or (self.session_id is not None and not _is_uuid(self.session_id))
            or not isinstance(self.request_fingerprint, str)
            or len(self.request_fingerprint) != 64
            or any(character not in "0123456789abcdef" for character in self.request_fingerprint)
            or self.response_mode not in (None, "detailed", "concise")
            or self.reasoning_effort not in (None, "low", "medium", "high", "xhigh")
            or self.task_mode not in (None, "shopping", "merchant_ops", "aftersales")
            or not isinstance(self.auto_task_mode, bool)
            or (self.ui_context is not None and not isinstance(self.ui_context, UiContext))
            or (
                self.routing_message is not None
                and (not isinstance(self.routing_message, str) or len(self.routing_message) > 8000)
            )
        ):
            raise ValueError("Invalid session command")


@dataclass(frozen=True, slots=True)
class FinishRunCommand:
    run_id: UUID
    status: RunStatus
    model_step_count: int
    tool_call_count: int
    failure_category: FailureCategory | None = None
    retryable: bool = False
    user_text: str | None = None
    assistant_text: str | None = None
    presentation: Presentation | None = None
    usage: RunUsage | None = None
    claim_token: UUID | None = None
    workflow: WorkflowPlan | None = None

    def __post_init__(self) -> None:
        counts_valid = (
            not isinstance(self.model_step_count, bool)
            and isinstance(self.model_step_count, int)
            and self.model_step_count >= 0
            and not isinstance(self.tool_call_count, bool)
            and isinstance(self.tool_call_count, int)
            and self.tool_call_count >= 0
        )
        success_valid = (
            self.status is RunStatus.SUCCEEDED
            and self.model_step_count >= 1
            and self.failure_category is None
            and self.retryable is False
            and isinstance(self.user_text, str)
            and isinstance(self.assistant_text, str)
        )
        failure_valid = (
            self.status is RunStatus.FAILED
            and isinstance(self.failure_category, FailureCategory)
            and self.failure_category is not FailureCategory.INTERRUPTED
            and self.user_text is None
            and self.assistant_text is None
        )
        interrupted_valid = (
            self.status is RunStatus.INTERRUPTED
            and self.failure_category is FailureCategory.INTERRUPTED
            and self.retryable is False
            and self.user_text is None
            and self.assistant_text is None
        )
        if (
            not _is_uuid(self.run_id)
            or self.status is RunStatus.RUNNING
            or not counts_valid
            or not isinstance(self.retryable, bool)
            or (self.workflow is not None and not isinstance(self.workflow, WorkflowPlan))
            or (
                self.presentation is not None
                and (
                    self.status is not RunStatus.SUCCEEDED
                    or not isinstance(self.presentation, Presentation)
                )
            )
            or not (success_valid or failure_valid or interrupted_valid)
        ):
            raise ValueError("Invalid session command")


@dataclass(frozen=True, slots=True)
class RunView:
    run_id: UUID
    session_id: UUID
    trace_id: UUID
    client_request_id: UUID
    status: RunStatus
    started_at: datetime
    completed_at: datetime | None
    failure_category: FailureCategory | None
    model_step_count: int
    tool_call_count: int
    retryable: bool
    created_at: datetime
    updated_at: datetime
    stage: Stage = "queued"
    progress_sequence: int = 0
    tool_name: SafeToolName | None = None
    cancel_requested: bool = False
    usage: RunUsage | None = None
    workflow: WorkflowPlan | None = None


@dataclass(frozen=True, slots=True)
class StartedRun:
    run: RunView
    history: tuple[CompletedTextPair, ...]
    references: SessionReferences = EMPTY_REFERENCES
    task_mode: TaskMode | None = None
    ui_context: UiContext | None = None
    workflow: WorkflowPlan | None = None
    workflow_goal: str | None = field(default=None, repr=False)
    reasoning_effort: ReasoningEffort | None = None
    previous_recommendation: Presentation | None = None
    recommendation_history: tuple[Presentation, ...] = ()


@dataclass(frozen=True, slots=True)
class DurableInput:
    message: str
    session_id: UUID
    client_request_id: UUID
    response_mode: ResponseMode | None = None
    task_mode: TaskMode | None = None
    ui_context: UiContext | None = None
    reasoning_effort: ReasoningEffort | None = None


@dataclass(frozen=True, slots=True)
class ClaimedRun:
    owner: SessionOwner
    started: StartedRun
    message: str
    claim_token: UUID
    deadline: datetime
    response_mode: ResponseMode | None = None
    task_mode: TaskMode | None = None
    ui_context: UiContext | None = None
    reasoning_effort: ReasoningEffort | None = None


@dataclass(frozen=True, slots=True)
class ExistingRun:
    run: RunView
    answer: str | None
    presentation: Presentation | None = None


@dataclass(frozen=True, slots=True)
class SessionView:
    session_id: UUID
    status: SessionStatus
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime
    version: int
    history: tuple[CompletedTextPair, ...]
    history_truncated: bool
    title: str | None = None


@dataclass(frozen=True, slots=True)
class RunPage:
    runs: tuple[RunView, ...]
    has_more: bool
    next_offset: int | None


@dataclass(frozen=True, slots=True)
class SessionSummary:
    session_id: UUID
    status: SessionStatus
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime
    version: int
    title: str | None = None


@dataclass(frozen=True, slots=True)
class SessionPage:
    sessions: tuple[SessionSummary, ...]
    has_more: bool
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class CompletedTurn:
    run_id: UUID
    completed_at: datetime
    messages: CompletedTextPair
    presentation: Presentation | None = None


@dataclass(frozen=True, slots=True)
class TurnPage:
    turns: tuple[CompletedTurn, ...]
    has_more: bool
    next_cursor: str | None
