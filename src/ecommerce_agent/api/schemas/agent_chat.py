from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ecommerce_agent.agent.application.contracts import AgentChatErrorCode
from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.presentation.models import Presentation


class _FrozenApiModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AgentChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=8_000)
    session_id: UUID | None = None
    client_request_id: UUID | None = None
    response_mode: ResponseMode | None = None
    task_mode: TaskMode | None = None
    ui_context: UiContext | None = None
    reasoning_effort: ReasoningEffort | None = None


class DurableChatRequest(AgentChatRequest):
    client_request_id: UUID


class AgentChatErrorResponse(_FrozenApiModel):
    code: AgentChatErrorCode
    message: str = Field(min_length=1, max_length=500)
    retryable: bool


class AgentChatSuccessResponse(_FrozenApiModel):
    status: Literal["success"] = "success"
    run_id: UUID
    answer: str = Field(min_length=1)
    model_steps: int = Field(ge=1)
    tool_calls: int = Field(ge=0)
    presentation: Presentation | None = None
    workflow: WorkflowPlan | None = None


class AgentChatFailureResponse(_FrozenApiModel):
    status: Literal["error"] = "error"
    run_id: UUID
    error: AgentChatErrorResponse
    model_steps: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    workflow: WorkflowPlan | None = None


class ValidationIssueResponse(_FrozenApiModel):
    path: tuple[str | int, ...]
    code: str
    message: Literal["Invalid value."] = "Invalid value."


class RequestValidationErrorDetail(_FrozenApiModel):
    code: Literal["INVALID_REQUEST"] = "INVALID_REQUEST"
    message: Literal["Request validation failed."] = "Request validation failed."
    issues: tuple[ValidationIssueResponse, ...]


class RequestValidationErrorResponse(_FrozenApiModel):
    status: Literal["error"] = "error"
    error: RequestValidationErrorDetail


class InternalErrorDetail(_FrozenApiModel):
    code: Literal["INTERNAL_ERROR"] = "INTERNAL_ERROR"
    message: Literal["The request could not be completed."] = "The request could not be completed."


class InternalErrorResponse(_FrozenApiModel):
    status: Literal["error"] = "error"
    error: InternalErrorDetail


class AuthenticationRequiredDetail(_FrozenApiModel):
    code: Literal["AUTHENTICATION_REQUIRED"] = "AUTHENTICATION_REQUIRED"
    message: Literal["Authentication is required."] = "Authentication is required."


class AuthenticationRequiredResponse(_FrozenApiModel):
    status: Literal["error"] = "error"
    error: AuthenticationRequiredDetail
