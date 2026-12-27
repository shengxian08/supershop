import asyncio
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ecommerce_agent.api.dependencies import (
    ActorResolver,
    get_actor_resolver,
    get_image_asset_service,
)
from ecommerce_agent.api.middleware.request_context import request_telemetry, set_request_actor
from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import RasterImage
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError

router = APIRouter(prefix="/commerce/assets", tags=["Private image assets"])
storefront_router = APIRouter(prefix="/storefront/products", tags=["Published product images"])
type Service = Annotated[ImageAssetService | None, Depends(get_image_asset_service)]
type Resolver = Annotated[ActorResolver, Depends(get_actor_resolver)]


class AssetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    asset_id: UUID
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    byte_size: int
    sha256: str
    width: int
    height: int
    source: Literal["upload", "generated", "edited"]
    created_at: datetime


class UploadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    asset: AssetResponse
    client_request_id: UUID
    replayed: bool


async def asset_error_handler(request: Request, error: Exception) -> JSONResponse:
    del request
    assert isinstance(error, AssetError)
    status = {
        "ASSET_FORBIDDEN": 403,
        "ASSET_AUTHENTICATION_REQUIRED": 401,
        "ASSET_NOT_FOUND": 404,
        "INVALID_IMAGE": 422,
        "ASSET_CONFLICT": 409,
        "ASSET_IN_PROGRESS": 409,
        "ASSET_CAPACITY_EXCEEDED": 429,
        "ASSET_UPLOAD_EXPIRED": 409,
        "ASSET_TIMEOUT": 504,
    }.get(error.code, 503)
    return JSONResponse(
        status_code=status,
        content={
            "status": "error",
            "error": {
                "code": error.code,
                "message": "The image asset request could not be completed.",
            },
        },
        headers={"Cache-Control": "no-store"},
    )


async def _actor(request: Request, resolver: ActorResolver) -> ActorContext:
    try:
        actor = await resolver.resolve(request)
    except AuthenticationError:
        raise AssetError("ASSET_AUTHENTICATION_REQUIRED") from None
    set_request_actor(request, actor)
    return actor


def _service(value: ImageAssetService | None) -> ImageAssetService:
    if value is None:
        raise AssetError("ASSET_STORAGE_UNAVAILABLE")
    return value


@router.post("/uploads", status_code=201, response_model=UploadResponse)
async def upload(request: Request, configured: Service, resolver: Resolver) -> JSONResponse:
    actor = await _actor(request, resolver)
    service = _service(configured)
    content_types = request.headers.getlist("content-type")
    ids = request.headers.getlist("x-client-request-id")
    if (
        len(content_types) != 1
        or content_types[0] not in {"image/png", "image/jpeg", "image/webp"}
        or len(ids) != 1
    ):
        raise AssetError("INVALID_IMAGE")
    request_id = None
    try:
        if len(ids[0]) == 36:
            request_id = UUID(ids[0])
    except ValueError:
        pass
    if request_id is None:
        raise AssetError("INVALID_IMAGE")
    async with service.upload_slot(actor):
        body = bytearray()
        try:
            async with asyncio.timeout(15):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 10_485_760:
                        return JSONResponse(
                            status_code=413,
                            content={
                                "status": "error",
                                "error": {
                                    "code": "REQUEST_TOO_LARGE",
                                    "message": "Image exceeds upload limit.",
                                },
                            },
                        )
                    body.extend(chunk)
            if not body:
                raise AssetError("INVALID_IMAGE")
            result = await service.upload(
                actor=actor,
                client_request_id=request_id,
                trace_id=request_telemetry(request).trace_id,
                image=RasterImage.model_validate(
                    {"data": bytes(body), "media_type": content_types[0]}
                ),
            )
        except TimeoutError:
            raise AssetError("ASSET_TIMEOUT") from None
    return JSONResponse(
        status_code=200 if result.replayed else 201,
        content=UploadResponse.model_validate(result).model_dump(mode="json"),
    )


@router.get("/{asset_id}", response_model=AssetResponse)
async def metadata(
    asset_id: UUID, request: Request, configured: Service, resolver: Resolver
) -> AssetResponse:
    actor = await _actor(request, resolver)
    return AssetResponse.model_validate(
        await _service(configured).metadata(actor=actor, asset_id=asset_id)
    )


@router.get("/{asset_id}/content")
async def content(
    asset_id: UUID, request: Request, configured: Service, resolver: Resolver
) -> Response:
    actor = await _actor(request, resolver)
    image = await _service(configured).content(actor=actor, asset_id=asset_id)
    return image_response(image)


@storefront_router.get("/{product_id}/images/{asset_id}")
async def published_content(
    product_id: UUID, asset_id: UUID, request: Request, configured: Service, resolver: Resolver,
) -> Response:
    actor = await _actor(request, resolver)
    image = await _service(configured).published_content(
        actor=actor, product_id=product_id, asset_id=asset_id,
    )
    return image_response(image)


def image_response(image: RasterImage) -> Response:
    return Response(
        image.data,
        media_type=image.media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Disposition": "inline",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )
