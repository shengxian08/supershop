from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ecommerce_agent.api.dependencies import get_image_job_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.commerce.image_jobs import ImageJobService
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import ImageUsage
from ecommerce_agent.media.jobs import ImageJobInput, ImageJobView, JobStatus

router = APIRouter(prefix="/commerce/image-jobs", tags=["Image generation and editing"])
type Service = Annotated[ImageJobService | None, Depends(get_image_job_service)]


class SubmitImageJob(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    client_request_id: UUID
    input: ImageJobInput


class ImageJobResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)
    job_id: UUID
    client_request_id: UUID
    status: JobStatus
    model: str
    input: ImageJobInput
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    output_asset_id: UUID | None
    error_code: str | None
    usage: ImageUsage | None
    provider_request_id: str | None
    replayed: bool


def _service(value: ImageJobService | None) -> ImageJobService:
    if value is None:
        raise AssetError("IMAGE_MODEL_UNAVAILABLE")
    return value


def _response(value: ImageJobView, status: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content=ImageJobResponse.model_validate(value).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.post("", response_model=ImageJobResponse, status_code=202)
async def submit(
    body: SubmitImageJob, request: Request, configured: Service, resolver: Resolver
) -> JSONResponse:
    actor = await _actor(request, resolver)
    job = await _service(configured).submit(
        actor=actor,
        client_request_id=body.client_request_id,
        trace_id=request_telemetry(request).trace_id,
        input=body.input,
    )
    return _response(job, 200 if job.replayed else 202)


@router.get("")
async def list_jobs(request: Request, configured: Service, resolver: Resolver) -> JSONResponse:
    actor = await _actor(request, resolver)
    jobs = await _service(configured).list(actor=actor)
    return JSONResponse(
        content={
            "items": [ImageJobResponse.model_validate(job).model_dump(mode="json") for job in jobs]
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{job_id}", response_model=ImageJobResponse)
async def get(
    job_id: UUID, request: Request, configured: Service, resolver: Resolver
) -> JSONResponse:
    actor = await _actor(request, resolver)
    return _response(await _service(configured).get(actor=actor, job_id=job_id))


@router.post("/{job_id}/cancel", response_model=ImageJobResponse)
async def cancel(
    job_id: UUID, request: Request, configured: Service, resolver: Resolver
) -> JSONResponse:
    actor = await _actor(request, resolver)
    return _response(await _service(configured).cancel(actor=actor, job_id=job_id))
