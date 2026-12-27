from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime

from ecommerce_agent.api.dependencies import get_cart_proposal_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.catalog_proposals import ConfirmRequest
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.cart_proposals import (
    CartProposal,
    CartProposalInput,
    CartProposalService,
    ClearExpiredCartProposalsResult,
    ExpiredCartProposalSummary,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel
from ecommerce_agent.security.actor import ActorContext

router = APIRouter(prefix="/commerce/cart-proposals", tags=["Cart confirmation"])
type Service = Annotated[CartProposalService | None, Depends(get_cart_proposal_service)]


class SubmitCartProposal(PurchaseModel):
    client_request_id: UUID
    input: CartProposalInput


class ClearExpiredRequest(PurchaseModel):
    expired_before: AwareDatetime | None = None


async def _call(
    request: Request,
    resolver: Resolver,
    service: CartProposalService | None,
    operation: Callable[
        [CartProposalService, ActorContext, UUID],
        Awaitable[
            CartProposal | tuple[CartProposal, ...]
            | ClearExpiredCartProposalsResult | ExpiredCartProposalSummary
        ],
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


@router.post("", response_model=CartProposal)
async def propose(
    body: SubmitCartProposal,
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


@router.get("/expired-summary", response_model=ExpiredCartProposalSummary)
async def expired_summary(request: Request, resolver: Resolver, service: Service) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda svc, actor, trace: svc.expired_summary(actor=actor),
    )


@router.post("/clear-expired", response_model=ClearExpiredCartProposalsResult)
async def clear_expired(
    body: ClearExpiredRequest,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda svc, actor, trace: svc.clear_expired(
            actor=actor, expired_before=body.expired_before,
        ),
    )


@router.get("/{proposal_id}", response_model=CartProposal)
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


@router.post("/{proposal_id}/confirm", response_model=CartProposal)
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


@router.post("/{proposal_id}/reject", response_model=CartProposal)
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
