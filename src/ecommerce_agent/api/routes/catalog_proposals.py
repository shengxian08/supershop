from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ecommerce_agent.api.dependencies import get_catalog_proposal_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.commerce import _error as catalog_error
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.commerce.contracts import CatalogManagementError
from ecommerce_agent.commerce.proposals import (
    CatalogProposal,
    CatalogProposalInput,
    CatalogProposalService,
    ProposalError,
)
from ecommerce_agent.security.actor import ActorContext

router = APIRouter(prefix="/commerce/proposals", tags=["Agent command confirmation"])
type Service = Annotated[CatalogProposalService | None, Depends(get_catalog_proposal_service)]


class ProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    client_request_id: UUID
    input: CatalogProposalInput


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    digest: str = Field(strict=True, pattern="^[0-9a-f]{64}$")


async def _call(
    request: Request,
    resolver: Resolver,
    service: CatalogProposalService | None,
    operation: Callable[
        [CatalogProposalService, ActorContext],
        Awaitable[CatalogProposal | tuple[CatalogProposal, ...]],
    ],
) -> JSONResponse:
    actor = await _actor(request, resolver)
    if service is None:
        return catalog_error("CATALOG_STORAGE_UNAVAILABLE")
    try:
        result = await operation(service, actor)
    except CatalogManagementError as error:
        return catalog_error(error.code)
    except ProposalError as error:
        statuses = {
            "PROPOSAL_NOT_FOUND": 404,
            "PROPOSAL_CONTENT_MISMATCH": 409,
            "PROPOSAL_REQUEST_CONFLICT": 409,
            "PROPOSAL_CAPACITY_EXCEEDED": 429,
            "INVALID_PROPOSAL": 422,
        }
        return JSONResponse(
            status_code=statuses.get(error.code, 500),
            content={
                "error": {
                    "code": error.code if error.code in statuses else "INTERNAL_ERROR",
                    "message": "Proposal operation could not be completed.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )
    body = (
        {"items": [item.model_dump(mode="json") for item in result]}
        if isinstance(result, tuple)
        else result.model_dump(mode="json")
    )
    return JSONResponse(content=body, headers={"Cache-Control": "no-store"})


@router.post("", response_model=CatalogProposal)
async def propose(
    body: ProposeRequest, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda app, actor: app.propose(
            actor=actor,
            client_request_id=body.client_request_id,
            trace_id=request_telemetry(request).trace_id,
            input=body.input,
        ),
    )


@router.get("")
async def list_proposals(request: Request, service: Service, resolver: Resolver) -> JSONResponse:
    return await _call(request, resolver, service, lambda app, actor: app.list(actor=actor))


@router.get("/{proposal_id}", response_model=CatalogProposal)
async def get(
    proposal_id: UUID, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda app, actor: app.get(actor=actor, proposal_id=proposal_id)
    )


@router.post("/{proposal_id}/confirm", response_model=CatalogProposal)
async def confirm(
    proposal_id: UUID, body: ConfirmRequest, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda app, actor: app.confirm(actor=actor, proposal_id=proposal_id, digest=body.digest),
    )


@router.post("/{proposal_id}/reject", response_model=CatalogProposal)
async def reject(
    proposal_id: UUID, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda app, actor: app.reject(actor=actor, proposal_id=proposal_id),
    )
