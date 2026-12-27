from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import (
    ActorResolver,
    get_actor_resolver,
    get_catalog_management_service,
)
from ecommerce_agent.api.error_mapping import authentication_required_response
from ecommerce_agent.api.middleware.request_context import request_telemetry, set_request_actor
from ecommerce_agent.api.schemas.agent_chat import (
    AuthenticationRequiredResponse,
    InternalErrorResponse,
    RequestValidationErrorResponse,
)
from ecommerce_agent.api.schemas.commerce import (
    CatalogAccessResponse,
    CatalogAuditPageResponse,
    CatalogErrorDetail,
    CatalogErrorResponse,
    CatalogMutationResponse,
    CatalogProductPageResponse,
    CatalogProductResponse,
    CreateProductRequest,
    ProductRemovalResponse,
    ProductStateRequest,
    UpdateProductRequest,
)
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.contracts import CatalogManagementError, ProductImageReference
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError

router = APIRouter(prefix="/commerce", tags=["Catalog management"])
_ERRORS = {
    "FORBIDDEN": (403, "Catalog permission is required."),
    "PRODUCT_NOT_FOUND": (404, "Product is not visible or does not exist."),
    "PRODUCT_VERSION_CONFLICT": (409, "Product has changed. Read it again before editing."),
    "PRODUCT_SKU_CONFLICT": (409, "SKU is already in use."),
    "PRODUCT_STATE_CONFLICT": (409, "Operation is not allowed in the current product state."),
    "IDEMPOTENCY_CONFLICT": (409, "Request identifier was used for different content."),
    "INVALID_CATALOG_INPUT": (422, "Catalog request is invalid."),
    "CATALOG_STORAGE_UNAVAILABLE": (503, "Catalog storage is unavailable."),
}
_RESPONSES: dict[int | str, dict[str, object]] = {
    status: {"model": CatalogErrorResponse} for status in (403, 404, 408, 409, 413, 503)
}
_RESPONSES.update({
    401: {"model": AuthenticationRequiredResponse},
    422: {"model": CatalogErrorResponse | RequestValidationErrorResponse},
    500: {"model": InternalErrorResponse},
})
type Service = Annotated[CatalogManagementService | None, Depends(get_catalog_management_service)]
type Resolver = Annotated[ActorResolver, Depends(get_actor_resolver)]


def _error(code: str) -> JSONResponse:
    status, message = _ERRORS.get(code, (500, "The request could not be completed."))
    safe_code = code if code in _ERRORS else "INTERNAL_ERROR"
    return JSONResponse(
        status_code=status,
        content=CatalogErrorResponse(
            error=CatalogErrorDetail(code=safe_code, message=message),
        ).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


async def _call(
    request: Request,
    resolver: ActorResolver,
    service: CatalogManagementService | None,
    schema: type[BaseModel],
    operation: Callable[[CatalogManagementService, ActorContext, UUID], Awaitable[object]],
    *,
    status_code: int = 200,
) -> JSONResponse:
    try:
        actor = await resolver.resolve(request)
    except AuthenticationError:
        response = authentication_required_response(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    set_request_actor(request, actor)
    if service is None:
        return _error("CATALOG_STORAGE_UNAVAILABLE")
    try:
        result = await operation(service, actor, request_telemetry(request).trace_id)
    except CatalogManagementError as error:
        return _error(error.code)
    body = schema.model_validate(result).model_dump(mode="json")
    if body.get("replayed") is True:
        status_code = 200
    return JSONResponse(
        status_code=status_code, content=body, headers={"Cache-Control": "no-store"},
    )


@router.get("/access", response_model=CatalogAccessResponse, responses=_RESPONSES)
async def access(request: Request, service: Service, resolver: Resolver) -> JSONResponse:
    return await _call(request, resolver, service, CatalogAccessResponse,
        lambda catalog, actor, _: catalog.access(actor=actor))


@router.post("/products", response_model=CatalogMutationResponse, status_code=201,
             responses={**_RESPONSES, 200: {"model": CatalogMutationResponse}})
async def create_product(
    body: CreateProductRequest, request: Request, service: Service, resolver: Resolver,
) -> JSONResponse:
    return await _call(request, resolver, service, CatalogMutationResponse,
        lambda catalog, actor, trace: catalog.create(
            actor=actor, trace_id=trace, client_request_id=body.client_request_id,
            sku=body.sku, name=body.name, description=body.description,
            price_minor=body.price_minor, currency=body.currency,
            category=body.category,
            images=tuple(ProductImageReference(image.asset_id, image.alt) for image in body.images)
                if body.images is not None else None,
            specifications=body.specifications.model_dump(mode="json", exclude_defaults=True)
                if body.specifications is not None else None,
        ), status_code=201)


@router.put("/products/{product_id}", response_model=CatalogMutationResponse, responses=_RESPONSES)
async def update_product(
    product_id: UUID, body: UpdateProductRequest, request: Request,
    service: Service, resolver: Resolver,
) -> JSONResponse:
    return await _call(request, resolver, service, CatalogMutationResponse,
        lambda catalog, actor, trace: catalog.update(
            actor=actor, trace_id=trace, client_request_id=body.client_request_id,
            product_id=product_id, expected_version=body.expected_version,
            name=body.name, description=body.description,
            price_minor=body.price_minor, currency=body.currency,
            category=body.category,
            images=tuple(ProductImageReference(image.asset_id, image.alt) for image in body.images)
                if body.images is not None else None,
            specifications=body.specifications.model_dump(mode="json", exclude_defaults=True)
                if body.specifications is not None else None,
        ))


@router.post("/products/{product_id}/delete", response_model=ProductRemovalResponse,
             responses=_RESPONSES)
async def remove_product(
    product_id: UUID, body: ProductStateRequest,
    request: Request, service: Service, resolver: Resolver,
) -> JSONResponse:
    return await _call(request, resolver, service, ProductRemovalResponse,
        lambda catalog, actor, trace: catalog.remove(
            actor=actor, trace_id=trace, client_request_id=body.client_request_id,
            product_id=product_id, expected_version=body.expected_version))


@router.post("/products/{product_id}/{operation}", response_model=CatalogMutationResponse,
             responses=_RESPONSES)
async def change_product_state(
    product_id: UUID, operation: Literal["publish", "unpublish", "archive"],
    body: ProductStateRequest, request: Request, service: Service, resolver: Resolver,
) -> JSONResponse:
    async def change(catalog: CatalogManagementService, actor: ActorContext, trace: UUID) -> object:
        command = {"publish": catalog.publish, "unpublish": catalog.unpublish,
                   "archive": catalog.archive}[operation]
        return await command(actor=actor, trace_id=trace, client_request_id=body.client_request_id,
                             product_id=product_id, expected_version=body.expected_version)
    return await _call(request, resolver, service, CatalogMutationResponse, change)


@router.get("/products", response_model=CatalogProductPageResponse, responses=_RESPONSES)
async def list_products(
    request: Request, service: Service, resolver: Resolver,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> JSONResponse:
    return await _call(request, resolver, service, CatalogProductPageResponse,
        lambda catalog, actor, _: catalog.list_products(actor=actor, limit=limit, cursor=cursor))


@router.get("/products/{product_id}", response_model=CatalogProductResponse, responses=_RESPONSES)
async def get_product(
    product_id: UUID, request: Request, service: Service, resolver: Resolver,
) -> JSONResponse:
    return await _call(request, resolver, service, CatalogProductResponse,
        lambda catalog, actor, _: catalog.get_product(actor=actor, product_id=product_id))


@router.get("/products/{product_id}/audit", response_model=CatalogAuditPageResponse,
            responses=_RESPONSES)
async def list_audit(
    product_id: UUID, request: Request, service: Service, resolver: Resolver,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> JSONResponse:
    return await _call(request, resolver, service, CatalogAuditPageResponse,
        lambda catalog, actor, _: catalog.list_audit(
            actor=actor, product_id=product_id, limit=limit, cursor=cursor,
        ))
