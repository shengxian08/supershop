from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import get_image_proposal_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.catalog_proposals import ConfirmRequest
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.image_jobs import SubmitImageJob
from ecommerce_agent.commerce.image_proposals import ImageProposalService
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.image_proposals import ImageProposal

router = APIRouter(prefix="/commerce/image-proposals", tags=["Image task confirmation"])
type Service = Annotated[ImageProposalService | None, Depends(get_image_proposal_service)]


def _service(value: ImageProposalService | None) -> ImageProposalService:
    if value is None:
        raise AssetError("IMAGE_MODEL_UNAVAILABLE")
    return value


def _response(value: ImageProposal) -> JSONResponse:
    return JSONResponse(
        content=value.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.post("", response_model=ImageProposal)
async def propose(
    body: SubmitImageJob, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    actor = await _actor(request, resolver)
    return _response(
        await _service(service).propose(
            actor=actor,
            client_request_id=body.client_request_id,
            trace_id=request_telemetry(request).trace_id,
            input=body.input,
        )
    )


@router.get("")
async def list_proposals(request: Request, service: Service, resolver: Resolver) -> JSONResponse:
    actor = await _actor(request, resolver)
    items = await _service(service).list(actor=actor)
    return JSONResponse(
        content={"items": [item.model_dump(mode="json") for item in items]},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{proposal_id}", response_model=ImageProposal)
async def get(
    proposal_id: UUID, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    actor = await _actor(request, resolver)
    return _response(await _service(service).get(actor=actor, proposal_id=proposal_id))


@router.post("/{proposal_id}/confirm", response_model=ImageProposal)
async def confirm(
    proposal_id: UUID, body: ConfirmRequest, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    actor = await _actor(request, resolver)
    return _response(
        await _service(service).confirm(actor=actor, proposal_id=proposal_id, digest=body.digest)
    )


@router.post("/{proposal_id}/reject", response_model=ImageProposal)
async def reject(
    proposal_id: UUID, request: Request, service: Service, resolver: Resolver
) -> JSONResponse:
    actor = await _actor(request, resolver)
    return _response(await _service(service).reject(actor=actor, proposal_id=proposal_id))
