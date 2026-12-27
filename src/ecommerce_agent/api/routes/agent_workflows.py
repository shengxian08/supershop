"""Read-only user task API; business projection lives behind the application port."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import ActorResolver, get_actor_resolver, get_workflow_service
from ecommerce_agent.api.error_mapping import authentication_required_response
from ecommerce_agent.api.middleware.request_context import set_request_actor
from ecommerce_agent.commerce.agent_workflows import WorkflowError, WorkflowService
from ecommerce_agent.security.authentication import AuthenticationError

router = APIRouter(prefix="/agent/workflows", tags=["Workflows"])
type Resolver = Annotated[ActorResolver, Depends(get_actor_resolver)]
type Service = Annotated[WorkflowService | None, Depends(get_workflow_service)]


def _error(error: WorkflowError) -> JSONResponse:
    status = {
        "WORKFLOW_NOT_FOUND": 404,
        "WORKFLOW_ACCESS_DENIED": 403,
        "WORKFLOW_STORAGE_UNAVAILABLE": 503,
    }[error.code]
    return JSONResponse(
        {"error": {"code": error.code, "message": "工作任务暂时无法读取。"}},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


@router.get("")
async def list_workflows(
    request: Request,
    resolver: Resolver,
    service: Service,
    cursor: UUID | None = None,
) -> JSONResponse:
    try:
        actor = await resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    set_request_actor(request, actor)
    if service is None:
        return _error(WorkflowError("WORKFLOW_STORAGE_UNAVAILABLE"))
    try:
        page = await service.list(actor, cursor)
    except WorkflowError as error:
        return _error(error)
    return JSONResponse(page.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@router.get("/{workflow_id}")
async def get_workflow(
    workflow_id: UUID,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    try:
        actor = await resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    set_request_actor(request, actor)
    if service is None:
        return _error(WorkflowError("WORKFLOW_STORAGE_UNAVAILABLE"))
    try:
        plan = await service.get(actor, workflow_id)
    except WorkflowError as error:
        return _error(error)
    return JSONResponse(plan.model_dump(mode="json"), headers={"Cache-Control": "no-store"})
