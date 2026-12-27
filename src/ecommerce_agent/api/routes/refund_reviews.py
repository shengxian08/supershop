from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_refund_review_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.aftersales import RefundError
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.commerce.refund_reviews import (
    ManagedRefundDetail,
    ManagedRefundPage,
    RefundRecheck,
    RefundReviewRepository,
    RefundReviewService,
    SubmitRefundRecheck,
)

router = APIRouter(prefix="/commerce/merchant/refunds", tags=["Merchant refund review"])
type Service = Annotated[RefundReviewService | None, Depends(get_refund_review_service)]


async def _call(
    request: Request,
    resolver: Resolver,
    service: RefundReviewService | None,
    operation: Callable[
        [RefundReviewRepository, PurchaseScope, UUID, str | None], Awaitable[BaseModel]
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
    except (RefundError, PurchaseError) as error:
        return JSONResponse(
            status_code=_ERRORS[error.code]
            if isinstance(error, PurchaseError)
            else (409 if error.code == "REFUND_REVIEW_REQUIRED" else 503),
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


@router.get("", response_model=ManagedRefundPage)
async def list_refunds(
    request: Request,
    resolver: Resolver,
    service: Service,
    cursor: UUID | None = None,
    state: Literal["attention", "all", "queued", "processing", "succeeded", "review"] = "attention",
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace, key: repo.list(
            who,
            key,
            state,
            cursor,
        ),
    )


@router.get("/{refund_id}", response_model=ManagedRefundDetail)
async def detail(
    refund_id: UUID,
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
            refund_id,
            key,
        ),
    )


@router.post("/{refund_id}/rechecks", response_model=RefundRecheck, status_code=202)
async def submit(
    refund_id: UUID,
    body: SubmitRefundRecheck,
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
            refund_id,
            body,
            trace,
            key,
        ),
        status=202,
    )


@router.get("/{refund_id}/rechecks/requests/{client_request_id}", response_model=RefundRecheck)
async def recheck(
    refund_id: UUID,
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
            refund_id,
            client_request_id,
        ),
    )
