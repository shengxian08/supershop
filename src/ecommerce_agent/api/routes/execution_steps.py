from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import get_execution_steps
from ecommerce_agent.api.persistence import session_error_response
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.execution.models import StepPage
from ecommerce_agent.execution.ports import StepStore
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import SessionOwner

router = APIRouter(prefix="/commerce/agent-runs", tags=["Execution steps"])


@router.get("/{run_id}/steps", response_model=StepPage)
async def steps(
    run_id: UUID,
    request: Request,
    resolver: Resolver,
    reader: Annotated[StepStore | None, Depends(get_execution_steps)],
    after: Annotated[int, Query(ge=0, le=2000)] = 0,
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if reader is None:
            raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
        page = await reader.read(
            SessionOwner(actor.tenant_id, actor.customer_id, actor.subject or ""), run_id, after
        )
    except SessionStoreError as error:
        response = session_error_response(request, error)
        response.headers["Cache-Control"] = "no-store"
        return response
    return JSONResponse(page.model_dump(mode="json"), headers={"Cache-Control": "no-store"})
