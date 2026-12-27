from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_fulfillment_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.fulfillment import (
    DispatchInput,
    FulfillmentRepository,
    FulfillmentService,
    FulfillmentView,
    MerchantNotification,
    MerchantNotificationPage,
    MerchantOrderDetail,
    MerchantOrderPage,
    ReceiveInput,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope

router = APIRouter(prefix="/commerce", tags=["Order fulfillment"])
type Service = Annotated[FulfillmentService | None, Depends(get_fulfillment_service)]


async def _call(
    request: Request,
    resolver: Resolver,
    service: FulfillmentService | None,
    operation: Callable[[FulfillmentRepository, PurchaseScope, UUID], Awaitable[BaseModel]],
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
    return JSONResponse(result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@router.get("/merchant/orders", response_model=MerchantOrderPage)
async def orders(
    request: Request,
    resolver: Resolver,
    service: Service,
    dispatchable_only: bool = False,
    cursor: Annotated[
        str | None,
        Query(
            pattern=r"^[01]:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
        ),
    ] = None,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace: (
            repo.orders(who, cursor, dispatchable_only=True)
            if dispatchable_only
            else repo.orders(who, cursor)
        ),
    )


@router.get("/merchant/notifications", response_model=MerchantNotificationPage)
async def notifications(
    request: Request,
    resolver: Resolver,
    service: Service,
    cursor: Annotated[
        str | None,
        Query(
            pattern=r"^[01]:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
        ),
    ] = None,
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.notifications(who, cursor)
    )


@router.post("/merchant/notifications/{notification_id}/read", response_model=MerchantNotification)
async def read_notification(
    notification_id: UUID,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace: repo.read_notification(who, notification_id),
    )


@router.get("/merchant/orders/{order_id}", response_model=MerchantOrderDetail)
async def detail(
    order_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.detail(who, order_id)
    )


@router.post("/merchant/orders/{order_id}/dispatch", response_model=FulfillmentView)
async def dispatch(
    order_id: UUID, body: DispatchInput, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace: repo.dispatch(who, order_id, body, trace),
    )


@router.get("/orders/{order_id}/fulfillment", response_model=FulfillmentView)
async def get(
    order_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(request, resolver, service, lambda repo, who, trace: repo.get(who, order_id))


@router.post("/orders/{order_id}/receive", response_model=FulfillmentView)
async def receive(
    order_id: UUID, body: ReceiveInput, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace: repo.receive(who, order_id, body, trace),
    )
