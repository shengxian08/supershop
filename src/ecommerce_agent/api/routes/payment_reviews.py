from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_payment_review_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.payments import _error
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.payment_reviews import (
    ManagedPaymentDetail,
    ManagedPaymentPage,
    PaymentRecheck,
    PaymentReviewRepository,
    PaymentReviewService,
    SubmitPaymentRecheck,
)
from ecommerce_agent.commerce.payments import PaymentError
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope

router = APIRouter(prefix="/commerce/merchant/payments", tags=["Merchant payment review"])
type Service = Annotated[PaymentReviewService | None, Depends(get_payment_review_service)]


async def _call(
    request: Request,
    resolver: Resolver,
    service: PaymentReviewService | None,
    operation: Callable[
        [PaymentReviewRepository, PurchaseScope, UUID, str | None], Awaitable[BaseModel]
    ],
    *,
    status: int = 200,
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if service is None:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        result = await operation(
            service.repository,
            scope(actor),
            request_telemetry(request).trace_id,
            service.provider_key,
        )
    except PaymentError as error:
        return _error(error)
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
    return JSONResponse(
        result.model_dump(mode="json"), status_code=status, headers={"Cache-Control": "no-store"}
    )


@router.get("", response_model=ManagedPaymentPage)
async def list_payments(
    request: Request,
    resolver: Resolver,
    service: Service,
    cursor: UUID | None = None,
    state: Literal["all", "creating", "open", "processing", "paid", "expired", "review"] = "review",
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.list(
            who,
            key,
            None if state == "all" else state,
            cursor,
        ),
    )


@router.get("/{payment_id}", response_model=ManagedPaymentDetail)
async def detail(
    payment_id: UUID,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.get(
            who,
            payment_id,
            key,
        ),
    )


@router.post("/{payment_id}/rechecks", response_model=PaymentRecheck, status_code=202)
async def submit(
    payment_id: UUID,
    body: SubmitPaymentRecheck,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.submit(
            who,
            payment_id,
            body,
            trace,
            key,
        ),
        status=202,
    )


@router.get("/{payment_id}/rechecks/{client_request_id}", response_model=PaymentRecheck)
async def recheck(
    payment_id: UUID,
    client_request_id: UUID,
    request: Request,
    resolver: Resolver,
    service: Service,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.recheck(
            who,
            payment_id,
            client_request_id,
        ),
    )
