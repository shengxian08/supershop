import logging
from typing import Annotated, assert_never
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from ecommerce_agent.agent.application.contracts import (
    AgentChatFailure,
    AgentChatSuccess,
    ReasoningOptions,
    RequestContext,
)
from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.persistent_contracts import ConversationInputError
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.dependencies import (
    ActorResolver,
    get_actor_resolver,
    get_agent_chat_service,
    get_persistent_chat_service,
)
from ecommerce_agent.api.error_mapping import (
    authentication_required_response,
    failure_schema,
    status_for_agent_failure,
    success_schema,
)
from ecommerce_agent.api.middleware.request_context import (
    request_log_fields,
    request_telemetry,
    set_request_actor,
    set_request_run_id,
    set_request_session_id,
)
from ecommerce_agent.api.persistence import (
    invalid_conversation_response,
    persistent_chat_response,
    session_error_response,
)
from ecommerce_agent.api.schemas.agent_chat import (
    AgentChatFailureResponse,
    AgentChatRequest,
    AgentChatSuccessResponse,
    AuthenticationRequiredResponse,
    InternalErrorResponse,
    RequestValidationErrorResponse,
)
from ecommerce_agent.api.schemas.sessions import (
    PersistentFailureResponse,
    PersistentSuccessResponse,
    SessionErrorResponse,
)
from ecommerce_agent.security.authentication import AuthenticationError
from ecommerce_agent.sessions.errors import SessionStoreError

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post(
    "/agent/chat",
    response_model=AgentChatSuccessResponse | PersistentSuccessResponse,
    responses={
        401: {"model": AuthenticationRequiredResponse},
        403: {"model": SessionErrorResponse},
        404: {"model": SessionErrorResponse},
        409: {"model": SessionErrorResponse | PersistentFailureResponse},
        422: {"model": RequestValidationErrorResponse},
        500: {"model": InternalErrorResponse | PersistentFailureResponse},
        502: {"model": AgentChatFailureResponse | PersistentFailureResponse},
        503: {"model": SessionErrorResponse},
        504: {"model": AgentChatFailureResponse | PersistentFailureResponse},
    },
)
async def agent_chat(
    request: Request,
    payload: AgentChatRequest,
    service: Annotated[AgentChatService, Depends(get_agent_chat_service)],
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    persistent_service: Annotated[
        PersistentAgentChatService | None, Depends(get_persistent_chat_service)
    ],
) -> Response:
    run_id = uuid4()
    set_request_run_id(request, run_id)
    logger.info("agent_chat_started", extra=request_log_fields(request))

    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        extra = request_log_fields(request)
        extra.update(http_status=401, error_code="AUTHENTICATION_REQUIRED")
        logger.warning("agent_chat_unauthenticated", extra=extra)
        return authentication_required_response(request)
    set_request_actor(request, actor)
    context = RequestContext(
        trace_id=request_telemetry(request).trace_id,
        run_id=run_id,
        actor=actor,
    )
    reasoning_options: ReasoningOptions = {}
    if payload.reasoning_effort is not None:
        reasoning_options["reasoning_effort"] = payload.reasoning_effort
    if persistent_service is not None:
        try:
            persistent_result = await persistent_service.chat(
                context=context,
                message=payload.message,
                session_id=payload.session_id,
                client_request_id=payload.client_request_id,
                response_mode=payload.response_mode,
                task_mode=payload.task_mode,
                ui_context=payload.ui_context,
                **reasoning_options,
            )
        except ConversationInputError:
            return invalid_conversation_response(request)
        except SessionStoreError as error:
            return session_error_response(request, error)
        set_request_run_id(request, persistent_result.run.run_id)
        set_request_session_id(request, persistent_result.run.session_id)
        response = persistent_chat_response(persistent_result)
        extra = request_log_fields(request)
        extra.update(
            http_status=response.status_code,
            model_steps=persistent_result.run.model_step_count,
            tool_calls=persistent_result.run.tool_call_count,
        )
        if persistent_result.run.failure_category is not None:
            extra["error_code"] = persistent_result.run.failure_category.value
        logger.info(
            "agent_chat_completed" if response.status_code == 200 else "agent_chat_failed",
            extra=extra,
        )
        return response
    if (
        payload.session_id is not None or payload.client_request_id is not None
        or (payload.ui_context is not None and payload.ui_context.workflow_id is not None)
    ):
        return invalid_conversation_response(request)
    result = await service.chat(
        context=context,
        message=payload.message,
        response_mode=payload.response_mode,
        task_mode=payload.task_mode,
        ui_context=payload.ui_context,
        **reasoning_options,
    )

    extra = request_log_fields(request)
    extra.update(model_steps=result.model_steps, tool_calls=result.tool_calls)
    if isinstance(result, AgentChatSuccess):
        extra["http_status"] = 200
        logger.info("agent_chat_completed", extra=extra)
        return JSONResponse(
            status_code=200,
            content=success_schema(result).model_dump(
                mode="json", exclude={"workflow"} if result.workflow is None else set(),
            ),
        )
    if isinstance(result, AgentChatFailure):
        status = status_for_agent_failure(result.error.code)
        extra.update(http_status=status, error_code=result.error.code)
        logger.warning("agent_chat_failed", extra=extra)
        return JSONResponse(
            status_code=status,
            content=failure_schema(result).model_dump(
                mode="json", exclude={"workflow"} if result.workflow is None else set(),
            ),
        )
    assert_never(result)
