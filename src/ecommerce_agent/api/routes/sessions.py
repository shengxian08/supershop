from contextlib import nullcontext
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from ecommerce_agent.agent.application.contracts import RequestContext
from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.persistent_contracts import (
    ConversationInputError,
    SubmissionOptions,
)
from ecommerce_agent.api.dependencies import (
    ActorResolver,
    PortfolioPurchaseRecovery,
    get_actor_resolver,
    get_persistent_chat_service,
    get_portfolio_purchase_recovery,
)
from ecommerce_agent.api.error_mapping import authentication_required_response
from ecommerce_agent.api.middleware.request_context import (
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
    AuthenticationRequiredResponse,
    DurableChatRequest,
    RequestValidationErrorDetail,
    RequestValidationErrorResponse,
    ValidationIssueResponse,
)
from ecommerce_agent.api.schemas.sessions import (
    CompletedAssistantResponse,
    CompletedMessageResponse,
    CompletedTurnResponse,
    CompletedUserResponse,
    DurableInputResponse,
    PersistentFailureResponse,
    PersistentSuccessResponse,
    PortfolioPurchaseOutcomeResponse,
    RunPageResponse,
    RunResponse,
    SessionErrorResponse,
    SessionPageResponse,
    SessionResponse,
    SessionSummaryResponse,
    TurnPageResponse,
)
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.execution.trace import TraceCapture, traced
from ecommerce_agent.security.authentication import AuthenticationError
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import RunStatus, RunView, SessionOwner
from ecommerce_agent.sessions.pagination import (
    decode_session_cursor,
    decode_turn_cursor,
    validate_page_limit,
)

router = APIRouter()


@router.get(
    "/agent/requests/{client_request_id}/purchase-outcome",
    response_model=PortfolioPurchaseOutcomeResponse,
    include_in_schema=False,
)
async def portfolio_purchase_outcome(
    request: Request,
    client_request_id: UUID,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
    recovery: Annotated[PortfolioPurchaseRecovery | None, Depends(get_portfolio_purchase_recovery)],
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None or recovery is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        run = await service.get_request(actor, client_request_id)
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_actor(request, actor)
    set_request_run_id(request, run.run_id)
    set_request_session_id(request, run.session_id)
    try:
        order_id = await recovery.recover(actor, run.run_id)
    except PurchaseError:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
        )
    return JSONResponse(
        content=PortfolioPurchaseOutcomeResponse(order_id=order_id).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


def _page_limit(value: str) -> int:
    if not value or any(character not in "0123456789" for character in value):
        raise ValueError("Invalid pagination")
    digits = value.lstrip("0")
    if not 1 <= len(digits) <= 2:
        raise ValueError("Invalid pagination")
    limit = int(digits)
    validate_page_limit(limit)
    return limit


def _invalid_page(location: str = "query") -> JSONResponse:
    response = RequestValidationErrorResponse(
        error=RequestValidationErrorDetail(
            issues=(ValidationIssueResponse(path=(location,), code="invalid"),),
        )
    )
    return JSONResponse(
        status_code=422,
        content=response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


_PAGE_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": AuthenticationRequiredResponse},
    404: {"model": SessionErrorResponse},
    422: {"model": RequestValidationErrorResponse},
    503: {"model": SessionErrorResponse},
}


@router.post(
    "/agent/requests",
    response_model=RunResponse,
    status_code=202,
    responses={
        **_PAGE_ERRORS,
        200: {"model": RunResponse},
        409: {"model": SessionErrorResponse},
        429: {"model": SessionErrorResponse},
    },
)
async def submit_request(
    request: Request,
    payload: DurableChatRequest,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
        )
    context = RequestContext(request_telemetry(request).trace_id, uuid4(), actor)
    set_request_actor(request, actor)
    options: SubmissionOptions = {}
    if payload.task_mode is not None:
        options["task_mode"] = payload.task_mode
    if payload.ui_context is not None:
        options["ui_context"] = payload.ui_context
    if payload.reasoning_effort is not None:
        options["reasoning_effort"] = payload.reasoning_effort
    try:
        journal: TraceCapture | None = getattr(request.app.state, "code_atlas_journal", None)
        owner = SessionOwner(actor.tenant_id, actor.customer_id, actor.subject or "")
        scope = journal.capture(owner, payload.client_request_id) if journal else nullcontext()
        async with scope:
            run = await _submit_with_trace(service, context, payload, options)
    except ConversationInputError:
        return invalid_conversation_response(request)
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_run_id(request, run.run_id)
    set_request_session_id(request, run.session_id)
    return JSONResponse(
        status_code=202 if run.status is RunStatus.RUNNING else 200,
        content=RunResponse.model_validate(run).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@traced("api", "HTTP 身份校验后进入 Agent 接口")
async def _submit_with_trace(
    service: PersistentAgentChatService, context: RequestContext,
    payload: DurableChatRequest, options: SubmissionOptions,
) -> RunView:
    return await service.submit(
        context=context, message=payload.message, session_id=payload.session_id,
        client_request_id=payload.client_request_id, response_mode=payload.response_mode, **options,
    )


@router.get(
    "/agent/requests/{client_request_id}/input",
    response_model=DurableInputResponse,
    responses=_PAGE_ERRORS,
)
async def request_input(
    request: Request,
    client_request_id: UUID,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        original = await service.get_input(actor, client_request_id)
    except SessionStoreError as error:
        return session_error_response(request, error)
    return JSONResponse(
        content=DurableInputResponse.model_validate(original).model_dump(
            mode="json",
            exclude_none=True,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/agent/requests/{client_request_id}/result",
    response_model=PersistentSuccessResponse,
    responses={
        **_PAGE_ERRORS,
        409: {"model": SessionErrorResponse | PersistentFailureResponse},
        500: {"model": PersistentFailureResponse},
        502: {"model": PersistentFailureResponse},
        504: {"model": PersistentFailureResponse},
    },
)
async def request_result(
    request: Request,
    client_request_id: UUID,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        result = await service.get_result(
            actor, client_request_id, request_telemetry(request).trace_id
        )
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_run_id(request, result.run.run_id)
    set_request_session_id(request, result.run.session_id)
    return persistent_chat_response(result)


@router.get("/agent/sessions", response_model=SessionPageResponse, responses=_PAGE_ERRORS)
async def list_sessions(
    request: Request,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
    limit: Annotated[str, Query(description="Decimal integer 1-50; default 20.")] = "20",
    cursor: Annotated[
        str | None, Query(description="Versioned base64url cursor; at most 256 characters.")
    ] = None,
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        response = authentication_required_response(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    try:
        page_limit = _page_limit(limit)
        decode_session_cursor(cursor)
    except ValueError:
        return _invalid_page()
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        page = await service.list_sessions(actor, limit=page_limit, cursor=cursor)
    except SessionStoreError as error:
        return session_error_response(request, error)
    response_body = SessionPageResponse(
        sessions=tuple(SessionSummaryResponse.model_validate(item) for item in page.sessions),
        has_more=page.has_more,
        next_cursor=page.next_cursor,
    )
    return JSONResponse(
        content=response_body.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.get(
    "/agent/sessions/{session_id}/turns", response_model=TurnPageResponse, responses=_PAGE_ERRORS
)
async def list_turns(
    request: Request,
    session_id: Annotated[str, Path(json_schema_extra={"format": "uuid"})],
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
    limit: Annotated[
        str, Query(description="Complete user/assistant pairs, 1-50; default 20.")
    ] = "20",
    cursor: Annotated[
        str | None, Query(description="Session-bound base64url cursor; at most 256 characters.")
    ] = None,
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        response = authentication_required_response(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    try:
        parsed_session_id = UUID(session_id)
    except ValueError:
        return _invalid_page("path")
    try:
        page_limit = _page_limit(limit)
        decode_turn_cursor(cursor, parsed_session_id)
    except ValueError:
        return _invalid_page()
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        page = await service.list_turns(actor, parsed_session_id, limit=page_limit, cursor=cursor)
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_session_id(request, parsed_session_id)
    response_body = TurnPageResponse(
        turns=tuple(
            CompletedTurnResponse(
                run_id=turn.run_id,
                completed_at=turn.completed_at,
                presentation=turn.presentation,
                messages=(
                    CompletedUserResponse(content=turn.messages[0]),
                    CompletedAssistantResponse(content=turn.messages[1]),
                ),
            )
            for turn in page.turns
        ),
        has_more=page.has_more,
        next_cursor=page.next_cursor,
    )
    return JSONResponse(
        content=response_body.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.get(
    "/agent/sessions/{session_id}",
    response_model=SessionResponse,
    responses={
        401: {"model": AuthenticationRequiredResponse},
        404: {"model": SessionErrorResponse},
        503: {"model": SessionErrorResponse},
    },
)
async def get_session(
    request: Request,
    session_id: UUID,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        session = await service.get_session(actor, session_id)
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_session_id(request, session.session_id)
    messages = tuple(
        item
        for user, assistant in session.history
        for item in (
            CompletedMessageResponse(role="user", content=user),
            CompletedMessageResponse(role="assistant", content=assistant),
        )
    )
    response = SessionResponse(
        session_id=session.session_id,
        status=session.status,
        created_at=session.created_at,
        updated_at=session.updated_at,
        last_activity_at=session.last_activity_at,
        version=session.version,
        messages=messages,
        history_truncated=session.history_truncated,
        title=session.title,
    )
    return JSONResponse(
        status_code=200,
        content=response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.delete(
    "/agent/sessions/{session_id}",
    status_code=204,
    responses={
        401: {"model": AuthenticationRequiredResponse},
        404: {"model": SessionErrorResponse},
        409: {"model": SessionErrorResponse},
        503: {"model": SessionErrorResponse},
    },
)
async def delete_session(
    request: Request,
    session_id: UUID,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        await service.delete_session(actor, session_id)
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_session_id(request, session_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get(
    "/agent/sessions/{session_id}/runs",
    response_model=RunPageResponse,
    responses={
        401: {"model": AuthenticationRequiredResponse},
        404: {"model": SessionErrorResponse},
        503: {"model": SessionErrorResponse},
    },
)
async def list_runs(
    request: Request,
    session_id: UUID,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0, le=1000)] = 0,
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        page = await service.list_runs(actor, session_id, limit=limit, offset=offset)
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_session_id(request, session_id)
    response = RunPageResponse(
        runs=tuple(RunResponse.model_validate(run) for run in page.runs),
        has_more=page.has_more,
        next_offset=page.next_offset,
    )
    return JSONResponse(
        status_code=200,
        content=response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/agent/requests/{client_request_id}", response_model=RunResponse, responses=_PAGE_ERRORS
)
@router.post(
    "/agent/requests/{client_request_id}/cancel", response_model=RunResponse, responses=_PAGE_ERRORS
)
async def request_status(
    request: Request,
    client_request_id: UUID,
    actor_resolver: Annotated[ActorResolver, Depends(get_actor_resolver)],
    service: Annotated[PersistentAgentChatService | None, Depends(get_persistent_chat_service)],
) -> Response:
    try:
        actor = await actor_resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    if service is None:
        return session_error_response(
            request, SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        )
    try:
        run = await (
            service.cancel_request(actor, client_request_id)
            if request.method == "POST"
            else service.get_request(actor, client_request_id)
        )
    except SessionStoreError as error:
        return session_error_response(request, error)
    set_request_session_id(request, run.session_id)
    return JSONResponse(
        content=RunResponse.model_validate(run).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )
