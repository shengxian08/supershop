import logging
from typing import assert_never

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ecommerce_agent.agent.application.contracts import (
    AgentChatErrorCode,
    AgentChatFailure,
    AgentChatSuccess,
)
from ecommerce_agent.api.middleware.request_context import (
    request_log_fields,
    trace_response_headers,
)
from ecommerce_agent.api.schemas.agent_chat import (
    AgentChatErrorResponse,
    AgentChatFailureResponse,
    AgentChatSuccessResponse,
    AuthenticationRequiredDetail,
    AuthenticationRequiredResponse,
    InternalErrorDetail,
    InternalErrorResponse,
    RequestValidationErrorDetail,
    RequestValidationErrorResponse,
    ValidationIssueResponse,
)

logger = logging.getLogger(__name__)


def status_for_agent_failure(code: AgentChatErrorCode) -> int:
    match code:
        case "TASK_ACCESS_DENIED":
            return 403
        case "RUN_TIMEOUT" | "MODEL_TIMEOUT":
            return 504
        case (
            "MODEL_PROVIDER_FAILED"
            | "MAX_STEPS_EXCEEDED"
            | "MAX_TOOL_CALLS_EXCEEDED"
            | "DUPLICATE_TOOL_CALL_ID"
            | "DUPLICATE_TOOL_CALL"
            | "INVALID_MODEL_RESPONSE"
            | "MODEL_ANSWER_TOO_LARGE"
        ):
            return 502
    assert_never(code)


def success_schema(result: AgentChatSuccess) -> AgentChatSuccessResponse:
    return AgentChatSuccessResponse(
        run_id=result.run_id,
        answer=result.answer,
        presentation=result.presentation,
        model_steps=result.model_steps,
        tool_calls=result.tool_calls,
        workflow=result.workflow,
    )


def failure_schema(result: AgentChatFailure) -> AgentChatFailureResponse:
    return AgentChatFailureResponse(
        run_id=result.run_id,
        error=AgentChatErrorResponse(
            code=result.error.code,
            message=result.error.message,
            retryable=result.error.retryable,
        ),
        model_steps=result.model_steps,
        tool_calls=result.tool_calls,
        workflow=result.workflow,
    )


def authentication_required_response(request: Request) -> JSONResponse:
    response = AuthenticationRequiredResponse(error=AuthenticationRequiredDetail())
    headers = trace_response_headers(request)
    headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        status_code=401,
        content=response.model_dump(mode="json"),
        headers=headers,
    )


def _safe_validation_issues(
    error: RequestValidationError,
) -> tuple[ValidationIssueResponse, ...]:
    issues: list[ValidationIssueResponse] = []
    for detail in error.errors():
        raw_location = detail.get("loc", ())
        location = tuple(part for part in raw_location if type(part) in (str, int))
        raw_code = detail.get("type", "invalid")
        code = raw_code if isinstance(raw_code, str) else "invalid"
        issues.append(ValidationIssueResponse(path=location, code=code))
    return tuple(issues)


async def request_validation_exception_handler(
    request: Request,
    error: Exception,
) -> JSONResponse:
    if not isinstance(error, RequestValidationError):
        raise TypeError("Expected RequestValidationError")
    response = RequestValidationErrorResponse(
        error=RequestValidationErrorDetail(issues=_safe_validation_issues(error))
    )
    extra = request_log_fields(request)
    extra.update(http_status=422, error_code="INVALID_REQUEST")
    logger.warning("agent_chat_failed", extra=extra)
    return JSONResponse(
        status_code=422,
        content=response.model_dump(mode="json"),
        headers=trace_response_headers(request),
    )


async def unexpected_exception_handler(
    request: Request,
    error: Exception,
) -> JSONResponse:
    extra = request_log_fields(request)
    extra.update(
        http_status=500,
        error_code="INTERNAL_ERROR",
        error_type=type(error).__name__,
    )
    logger.error("agent_chat_failed", extra=extra)
    response = InternalErrorResponse(error=InternalErrorDetail())
    return JSONResponse(
        status_code=500,
        content=response.model_dump(mode="json"),
        headers=trace_response_headers(request),
    )
