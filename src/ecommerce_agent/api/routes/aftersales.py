from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_aftersales_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.aftersales import (
    AfterSaleAction,
    AfterSaleDetail,
    AfterSaleInput,
    AfterSalePage,
    AfterSaleReceipt,
    AfterSaleRepository,
    RefundError,
)
from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.purchasing import (
    CancelBeforeDispatchInput,
    PurchaseError,
    PurchaseOrder,
    PurchaseScope,
    scope,
)

router = APIRouter(prefix="/commerce", tags=["Aftersales"])
type Service = Annotated[AfterSaleService | None, Depends(get_aftersales_service)]


async def _call(
    request: Request,
    resolver: Resolver,
    service: AfterSaleService | None,
    operation: Callable[
        [AfterSaleRepository, PurchaseScope, UUID, str | None], Awaitable[BaseModel]
    ],
    *,
    status: int = 200,
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if service is None:
            raise RefundError("REFUND_STORAGE_UNAVAILABLE")
        result = await operation(
            service.repository,
            scope(actor),
            request_telemetry(request).trace_id,
            service.provider_key,
        )
    except (PurchaseError, RefundError) as error:
        code = (
            _ERRORS[error.code]
            if isinstance(error, PurchaseError)
            else (409 if error.code == "REFUND_REVIEW_REQUIRED" else 503)
        )
        return JSONResponse(
            status_code=code,
            content={
                "error": {
                    "code": error.code,
                    "message": "Commerce operation could not be completed.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        result.model_dump(mode="json"), status_code=status, headers={"Cache-Control": "no-store"}
    )


@router.get("/aftersales/requests/{client_request_id}", response_model=AfterSaleReceipt)
async def receipt(
    client_request_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.receipt(who, client_request_id),
    )


@router.get("/aftersales", response_model=AfterSalePage)
async def customer_list(
    request: Request, resolver: Resolver, service: Service, cursor: UUID | None = None
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace, key: repo.list(who, False, cursor)
    )


@router.get("/merchant/aftersales", response_model=AfterSalePage)
async def merchant_list(
    request: Request, resolver: Resolver, service: Service, cursor: UUID | None = None
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace, key: repo.list(who, True, cursor)
    )


@router.get("/aftersales/{case_id}", response_model=AfterSaleDetail)
async def customer_detail(
    case_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace, key: repo.get(who, case_id)
    )


@router.get("/merchant/aftersales/{case_id}", response_model=AfterSaleDetail)
async def merchant_detail(
    case_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace, key: repo.get(who, case_id, True)
    )


@router.post("/orders/{order_id}/aftersales", response_model=AfterSaleReceipt, status_code=202)
async def create(
    order_id: UUID, body: AfterSaleInput, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.create(who, order_id, body, trace, key),
        status=202,
    )


@router.post("/orders/{order_id}/cancel-before-dispatch", response_model=PurchaseOrder)
async def cancel_before_dispatch(
    order_id: UUID, body: CancelBeforeDispatchInput, request: Request, resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request, resolver, service,
        lambda repo, who, trace, key: repo.cancel_before_dispatch(
            who, order_id, body.client_request_id, trace, key,
            service.notification_url if service is not None else None,
        ),
    )


@router.post("/aftersales/{case_id}/actions", response_model=AfterSaleReceipt)
async def customer_action(
    case_id: UUID, body: AfterSaleAction, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.action(who, case_id, body, trace, key),
    )


@router.post("/merchant/aftersales/{case_id}/actions", response_model=AfterSaleReceipt)
async def merchant_action(
    case_id: UUID, body: AfterSaleAction, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.action(
            who,
            case_id,
            body,
            trace,
            key,
            True,
            service.notification_url if service is not None else None,
        ),
    )
