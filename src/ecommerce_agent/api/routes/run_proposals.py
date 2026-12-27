from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import get_run_proposals
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.commerce.run_proposals import RunProposalPage, RunProposalReader

router = APIRouter(prefix="/commerce/agent-runs", tags=["Run proposals"])


@router.get("/{run_id}/proposals", response_model=RunProposalPage)
async def proposals(
    run_id: UUID,
    request: Request,
    resolver: Resolver,
    reader: Annotated[RunProposalReader | None, Depends(get_run_proposals)],
    cursor: str | None = None,
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if reader is None:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        result = await reader.read(scope(actor), run_id, cursor)
    except PurchaseError as error:
        return JSONResponse(
            status_code=_ERRORS[error.code],
            content={"error": {"code": error.code, "message": "Run proposals could not be read."}},
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})
