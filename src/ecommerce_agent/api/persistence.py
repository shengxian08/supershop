from fastapi import Request
from fastapi.responses import JSONResponse

from ecommerce_agent.agent.application.persistent_contracts import PersistentChatResult
from ecommerce_agent.api.middleware.request_context import request_telemetry, trace_response_headers
from ecommerce_agent.api.schemas.agent_chat import (
    RequestValidationErrorDetail,
    RequestValidationErrorResponse,
    ValidationIssueResponse,
)
from ecommerce_agent.api.schemas.sessions import (
    PersistentErrorDetail,
    PersistentFailureResponse,
    PersistentSuccessResponse,
    SessionErrorResponse,
)
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import FailureCategory, RunStatus

_FAILURE_MESSAGES: dict[FailureCategory, str] = {
    FailureCategory.TASK_ACCESS_DENIED: "当前权限不允许执行此任务。请选择可用任务。",
    FailureCategory.RUN_TIMEOUT: "Agent Run timed out.",
    FailureCategory.MODEL_TIMEOUT: "Model invocation timed out.",
    FailureCategory.MODEL_PROVIDER_FAILED: "Model provider failed.",
    FailureCategory.MAX_STEPS_EXCEEDED: "Agent Run exceeded the model step limit.",
    FailureCategory.MAX_TOOL_CALLS_EXCEEDED: "Agent Run exceeded the Tool call limit.",
    FailureCategory.DUPLICATE_TOOL_CALL_ID: "Model reused a Tool Call ID.",
    FailureCategory.DUPLICATE_TOOL_CALL: "Model repeated an equivalent Tool Call.",
    FailureCategory.INVALID_MODEL_RESPONSE: "Model returned an invalid response.",
    FailureCategory.MODEL_ANSWER_TOO_LARGE: "Model answer exceeded the allowed size.",
    FailureCategory.INTERNAL_ERROR: "The request could not be completed.",
    FailureCategory.INTERRUPTED: "The previous run was interrupted; start a new request.",
}


def invalid_conversation_response(request: Request) -> JSONResponse:
    response = RequestValidationErrorResponse(
        error=RequestValidationErrorDetail(
            issues=(ValidationIssueResponse(path=("body",), code="invalid"),),
        )
    )
    return JSONResponse(
        status_code=422,
        content=response.model_dump(mode="json"),
        headers=trace_response_headers(request),
    )


def session_error_response(request: Request, error: SessionStoreError) -> JSONResponse:
    if error.code is SessionStoreErrorCode.RESOURCE_LIMIT_REACHED:
        status = 429
    elif error.code is SessionStoreErrorCode.SESSION_NOT_FOUND:
        status = 404
    elif error.code is SessionStoreErrorCode.ACTOR_NOT_PROVISIONED:
        status = 403
    elif error.code is SessionStoreErrorCode.STORAGE_UNAVAILABLE:
        status = 503
    else:
        status = 409
    response = SessionErrorResponse(
        trace_id=request_telemetry(request).trace_id,
        error=PersistentErrorDetail(
            code=error.code,
            message=str(error),
            retryable=error.code
            in {
                SessionStoreErrorCode.STORAGE_UNAVAILABLE,
                SessionStoreErrorCode.RESOURCE_LIMIT_REACHED,
            },
        ),
    )
    return JSONResponse(
        status_code=status,
        content=response.model_dump(mode="json"),
        headers={
            **trace_response_headers(request),
            "Cache-Control": "no-store",
            **({"Retry-After": "60"} if status == 429 else {}),
        },
    )


def persistent_chat_response(result: PersistentChatResult) -> JSONResponse:
    run = result.run
    if run.status is RunStatus.SUCCEEDED and result.answer is not None:
        response = PersistentSuccessResponse(
            session_id=run.session_id,
            run_id=run.run_id,
            trace_id=result.trace_id,
            answer=result.answer,
            presentation=result.presentation,
            model_steps=run.model_step_count,
            tool_calls=run.tool_call_count,
            replayed=result.replayed,
            workflow=run.workflow,
        )
        return JSONResponse(
            status_code=200,
            content=response.model_dump(mode="json"),
            headers={"Cache-Control": "no-store"},
        )
    category = run.failure_category or FailureCategory.INTERNAL_ERROR
    if category is FailureCategory.TASK_ACCESS_DENIED:
        status = 403
    elif category in {FailureCategory.RUN_TIMEOUT, FailureCategory.MODEL_TIMEOUT}:
        status = 504
    elif category is FailureCategory.INTERRUPTED:
        status = 409
    elif category is FailureCategory.INTERNAL_ERROR:
        status = 500
    else:
        status = 502
    failure = PersistentFailureResponse(
        session_id=run.session_id,
        run_id=run.run_id,
        trace_id=result.trace_id,
        model_steps=run.model_step_count,
        tool_calls=run.tool_call_count,
        replayed=result.replayed,
        workflow=run.workflow,
        error=PersistentErrorDetail(
            code=category,
            message=_FAILURE_MESSAGES[category],
            retryable=run.retryable,
        ),
    )
    return JSONResponse(
        status_code=status,
        content=failure.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )
