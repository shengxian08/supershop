from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.sessions.errors import SessionStoreErrorCode
from ecommerce_agent.sessions.models import FailureCategory, RunStatus, SessionStatus
from ecommerce_agent.sessions.progress import SafeToolName, Stage


class _SessionApiModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)


class DurableInputResponse(_SessionApiModel):
    message: str = Field(min_length=1, max_length=8000)
    session_id: UUID
    client_request_id: UUID
    response_mode: Literal["detailed", "concise"] | None = None
    task_mode: Literal["shopping", "merchant_ops", "aftersales"] | None = None
    ui_context: UiContext | None = None
    reasoning_effort: ReasoningEffort | None = None


class PortfolioPurchaseOutcomeResponse(_SessionApiModel):
    order_id: UUID | None


class PersistentSuccessResponse(_SessionApiModel):
    status: Literal["success"] = "success"
    session_id: UUID
    run_id: UUID
    trace_id: UUID
    answer: str = Field(min_length=1, max_length=32768)
    model_steps: int = Field(ge=1)
    tool_calls: int = Field(ge=0)
    replayed: bool
    presentation: Presentation | None = None
    workflow: WorkflowPlan | None = None


class PersistentErrorDetail(_SessionApiModel):
    code: FailureCategory | SessionStoreErrorCode
    message: str = Field(min_length=1, max_length=500)
    retryable: bool = False


class SessionErrorResponse(_SessionApiModel):
    status: Literal["error"] = "error"
    trace_id: UUID
    error: PersistentErrorDetail


class PersistentFailureResponse(SessionErrorResponse):
    session_id: UUID
    run_id: UUID
    model_steps: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    replayed: bool
    workflow: WorkflowPlan | None = None


class CompletedMessageResponse(_SessionApiModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=32768)


class SessionResponse(_SessionApiModel):
    session_id: UUID
    status: SessionStatus
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime
    version: int = Field(ge=0, le=1000)
    messages: tuple[CompletedMessageResponse, ...] = Field(max_length=20)
    history_truncated: bool
    title: str | None = None


class RunResponse(_SessionApiModel):
    stage: Stage = "queued"
    progress_sequence: int = Field(default=0, ge=0)
    tool_name: SafeToolName | None = None
    cancel_requested: bool = False
    usage: RunUsage | None = None
    workflow: WorkflowPlan | None = None
    run_id: UUID
    session_id: UUID
    trace_id: UUID
    client_request_id: UUID
    status: RunStatus
    started_at: datetime
    completed_at: datetime | None
    failure_category: FailureCategory | None
    model_step_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    retryable: bool
    created_at: datetime
    updated_at: datetime


class RunPageResponse(_SessionApiModel):
    runs: tuple[RunResponse, ...] = Field(max_length=50)
    has_more: bool
    next_offset: int | None


class SessionSummaryResponse(_SessionApiModel):
    session_id: UUID
    status: SessionStatus
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime
    version: int = Field(ge=0, le=1000)
    title: str | None = None


class SessionPageResponse(_SessionApiModel):
    sessions: tuple[SessionSummaryResponse, ...] = Field(max_length=50)
    has_more: bool
    next_cursor: str | None = Field(max_length=256)


class CompletedUserResponse(_SessionApiModel):
    role: Literal["user"] = "user"
    content: str = Field(min_length=1, max_length=8000)


class CompletedAssistantResponse(_SessionApiModel):
    role: Literal["assistant"] = "assistant"
    content: str = Field(min_length=1, max_length=32768)


class CompletedTurnResponse(_SessionApiModel):
    run_id: UUID
    completed_at: datetime
    messages: tuple[CompletedUserResponse, CompletedAssistantResponse]
    presentation: Presentation | None = None


class TurnPageResponse(_SessionApiModel):
    turns: tuple[CompletedTurnResponse, ...] = Field(max_length=50)
    has_more: bool
    next_cursor: str | None = Field(max_length=256)
