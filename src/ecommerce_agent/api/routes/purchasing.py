from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_purchasing_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.commerce.purchasing import (
    CartChange,
    CartView,
    CheckoutInput,
    ClosedOrderPreview,
    InventoryAdjustment,
    InventoryEvent,
    InventoryView,
    PurchaseError,
    PurchaseOrder,
    PurchaseOrderPage,
    PurchaseScope,
    PurchasingRepository,
    PurchasingService,
    scope,
)

router = APIRouter(prefix="/commerce", tags=["Stock and purchasing"])
type Service = Annotated[PurchasingService | None, Depends(get_purchasing_service)]


_ERRORS = {
    "PURCHASE_FORBIDDEN": 403,
    "PURCHASE_NOT_FOUND": 404,
    "PURCHASE_CONFLICT": 409,
    "CART_CHANGED": 409,
    "CHECKOUT_CHANGED": 409,
    "CART_EMPTY": 409,
    "PRODUCT_UNAVAILABLE": 409,
    "STOCK_INSUFFICIENT": 409,
    "STOCK_CHANGED": 409,
    "INVALID_PURCHASE": 422,
    "PURCHASE_CAPACITY": 429,
    "ORDER_STATE_CONFLICT": 409,
    "PURCHASE_STORAGE_UNAVAILABLE": 503,
    "PAYMENT_IN_PROGRESS": 409,
}


async def _call(
    request: Request,
    resolver: Resolver,
    service: PurchasingService | None,
    operation: Callable[
        [PurchasingRepository, PurchaseScope, UUID],
        Awaitable[BaseModel | tuple[InventoryEvent, ...]],
    ],
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if service is None:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        result = await operation(
            service.repository, scope(actor), request_telemetry(request).trace_id
        )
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
    body = (
        {"items": [item.model_dump(mode="json") for item in result]}
        if isinstance(result, tuple)
        else result.model_dump(mode="json")
    )
    return JSONResponse(content=body, headers={"Cache-Control": "no-store"})


@router.get("/inventory/{product_id}", response_model=InventoryView)
async def inventory(
    product_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.inventory(who, product_id)
    )


@router.post("/inventory/{product_id}/adjust", response_model=InventoryView)
async def adjust(
    product_id: UUID,
    body: InventoryAdjustment,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace: repo.adjust(who, product_id, body, trace),
    )


@router.get("/inventory/{product_id}/events")
async def events(
    product_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.inventory_events(who, product_id)
    )


@router.get("/cart", response_model=CartView)
async def cart(request: Request, resolver: Resolver, service: Service) -> JSONResponse:
    return await _call(request, resolver, service, lambda repo, who, trace: repo.cart(who))


@router.post("/cart/items", response_model=CartView)
async def change_cart(
    body: CartChange, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.change_cart(who, body, trace)
    )


@router.post("/checkout", response_model=PurchaseOrder)
async def checkout(
    body: CheckoutInput, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.checkout(who, body, trace)
    )


@router.get("/orders", response_model=PurchaseOrderPage)
async def orders(
    request: Request, resolver: Resolver, service: Service,
    cursor: Annotated[str | None, Query(max_length=38)] = None,
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.orders(who, cursor)
    )


@router.get("/orders/closed-summary", response_model=ClosedOrderPreview)
async def closed_order_summary(
    request: Request, resolver: Resolver, service: Service,
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.closed_order_summary(who),
    )


@router.get("/orders/{order_id}", response_model=PurchaseOrder)
async def order(
    order_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.order(who, order_id)
    )


@router.post("/orders/{order_id}/cancel", response_model=PurchaseOrder)
async def cancel(
    order_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.cancel(who, order_id, trace)
    )


@router.get("/orders/{order_id}/visibility", response_model=PurchaseOrder)
async def order_visibility(
    order_id: UUID, request: Request, resolver: Resolver, service: Service,
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.order_visibility(who, order_id),
    )
