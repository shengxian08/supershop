from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import get_dispatch_proposal_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.catalog_proposals import ConfirmRequest
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.dispatch_proposals import (
    ConfirmDispatchBatchInput,
    ConfirmedDispatchBatch,
    DispatchProposal,
    DispatchProposalInput,
    DispatchProposalService,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel
from ecommerce_agent.security.actor import ActorContext

router = APIRouter(prefix="/commerce/dispatch-proposals", tags=["Dispatch confirmation"])
type Service = Annotated[DispatchProposalService | None, Depends(get_dispatch_proposal_service)]


class SubmitDispatchProposal(PurchaseModel):
    client_request_id: UUID
    input: DispatchProposalInput


async def _call(
    request: Request,
    resolver: Resolver,
    service: DispatchProposalService | None,
    operation: Callable[
        [DispatchProposalService, ActorContext, UUID],
        Awaitable[DispatchProposal | ConfirmedDispatchBatch | tuple[DispatchProposal, ...]],
    ],
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if service is None:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        result = await operation(service, actor, request_telemetry(request).trace_id)
    except PurchaseError as error:
        return JSONResponse(
            status_code=_ERRORS[error.code],
            content={
                "error": {
                    "code": error.code,
                    "message": "Commerce operation could not be completed.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )
    content = (
        {"items": [item.model_dump(mode="json") for item in result]}
        if isinstance(result, tuple)
        else result.model_dump(mode="json")
    )
    return JSONResponse(content=content, headers={"Cache-Control": "no-store"})


@router.post("", response_model=DispatchProposal)
async def propose(
    body: SubmitDispatchProposal,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda svc, actor, trace: svc.propose(
            actor=actor,
            client_request_id=body.client_request_id,
            trace_id=trace,
            input=body.input,
        ),
    )


@router.get("")
async def list_proposals(request: Request, resolver: Resolver, service: Service) -> JSONResponse:
    return await _call(request, resolver, service, lambda svc, actor, trace: svc.list(actor=actor))


@router.get("/{proposal_id}", response_model=DispatchProposal)
async def get(
    proposal_id: UUID,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda svc, actor, trace: svc.get(
            actor=actor,
            proposal_id=proposal_id,
        ),
    )


@router.post("/confirm-batch", response_model=ConfirmedDispatchBatch)
async def confirm_batch(
    body: ConfirmDispatchBatchInput,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda svc, actor, trace: svc.confirm_batch(actor=actor, input=body),
    )


@router.post("/{proposal_id}/confirm", response_model=DispatchProposal)
async def confirm(
    proposal_id: UUID,
    body: ConfirmRequest,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda svc, actor, trace: svc.confirm(
            actor=actor,
            proposal_id=proposal_id,
            digest=body.digest,
        ),
    )


@router.post("/{proposal_id}/reject", response_model=DispatchProposal)
async def reject(
    proposal_id: UUID,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda svc, actor, trace: svc.reject(
            actor=actor,
            proposal_id=proposal_id,
        ),
    )
