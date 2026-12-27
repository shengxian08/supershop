from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import (
    ActorResolver,
    get_actor_resolver,
    get_storefront_service,
)
from ecommerce_agent.api.error_mapping import authentication_required_response
from ecommerce_agent.api.middleware.request_context import set_request_actor
from ecommerce_agent.api.routes.commerce import _RESPONSES, _error
from ecommerce_agent.api.schemas.commerce import StorefrontDetailResponse, StorefrontPageResponse
from ecommerce_agent.commerce.contracts import CatalogManagementError
from ecommerce_agent.commerce.storefront import StorefrontService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError

router = APIRouter(prefix="/storefront", tags=["Published catalog"])
type Service = Annotated[StorefrontService | None, Depends(get_storefront_service)]
type Resolver = Annotated[ActorResolver, Depends(get_actor_resolver)]


async def _read(
    request: Request, resolver: ActorResolver, service: StorefrontService | None,
    schema: type[BaseModel],
    operation: Callable[[StorefrontService, ActorContext], Awaitable[object]],
) -> JSONResponse:
    try:
        actor = await resolver.resolve(request)
    except AuthenticationError:
        return authentication_required_response(request)
    set_request_actor(request, actor)
    if service is None:
        return _error("CATALOG_STORAGE_UNAVAILABLE")
    try:
        result = await operation(service, actor)
    except CatalogManagementError as error:
        return _error(error.code)
    return JSONResponse(schema.model_validate(result).model_dump(mode="json"),
                        headers={"Cache-Control": "no-store"})


@router.get("/products", response_model=StorefrontPageResponse, responses=_RESPONSES)
async def list_products(
    request: Request, resolver: Resolver, service: Service,
    query: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    category: Annotated[str | None, Query()] = None,
) -> JSONResponse:
    return await _read(request, resolver, service, StorefrontPageResponse,
        lambda shop, actor: shop.list_products(
            actor=actor, query=query, limit=limit, cursor=cursor, category=category))


@router.get("/products/{product_id}", response_model=StorefrontDetailResponse,
            responses=_RESPONSES)
async def get_product(
    product_id: UUID, request: Request, resolver: Resolver, service: Service,
) -> JSONResponse:
    return await _read(request, resolver, service, StorefrontDetailResponse,
        lambda shop, actor: shop.get_product(actor=actor, product_id=product_id))
