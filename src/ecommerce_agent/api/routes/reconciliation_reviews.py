from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_reconciliation_reviews
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.commerce.reconciliation_reviews import (
    ReconciliationReviewRepository,
    ReviewDetail,
    ReviewError,
    ReviewEventPage,
    ReviewFilter,
    ReviewQueue,
    ReviewReceipt,
    SubmitReview,
)

router = APIRouter(prefix="/commerce/merchant/reconciliation-reviews", tags=["Bill investigations"])
type Repository = Annotated[
    ReconciliationReviewRepository | None, Depends(get_reconciliation_reviews)
]


async def _call(
    request: Request,
    resolver: Resolver,
    repository: Repository,
    operation: Callable[
        [ReconciliationReviewRepository, PurchaseScope, UUID], Awaitable[BaseModel]
    ],
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if repository is None:
            raise ReviewError("BILL_REVIEW_STORAGE_UNAVAILABLE")
        result = await operation(repository, scope(actor), request_telemetry(request).trace_id)
    except (ReviewError, PurchaseError) as error:
        status = (
            _ERRORS[error.code]
            if isinstance(error, PurchaseError)
            else {
                "BILL_REVIEW_CONFLICT": 409,
                "BILL_REVIEW_INVALID": 409,
                "BILL_REVIEW_CAPACITY": 429,
            }.get(error.code, 503)
        )
        return JSONResponse(
            status_code=status,
            content={
                "error": {
                    "code": error.code,
                    "message": "Review operation could not be completed.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@router.get("/queue", response_model=ReviewQueue)
async def queue(
    request: Request,
    resolver: Resolver,
    repository: Repository,
    state: ReviewFilter = "attention",
    cursor: str | None = None,
) -> JSONResponse:
    return await _call(
        request, resolver, repository, lambda repo, who, trace: repo.queue(who, state, cursor)
    )


@router.get("/requests/{client_request_id}", response_model=ReviewReceipt)
async def recover(
    client_request_id: UUID, request: Request, resolver: Resolver, repository: Repository
) -> JSONResponse:
    return await _call(
        request, resolver, repository, lambda repo, who, trace: repo.recover(who, client_request_id)
    )


@router.get("/{report_id}/entries/{ordinal}", response_model=ReviewDetail)
async def detail(
    report_id: UUID, ordinal: int, request: Request, resolver: Resolver, repository: Repository
) -> JSONResponse:
    return await _call(
        request, resolver, repository, lambda repo, who, trace: repo.detail(who, report_id, ordinal)
    )


@router.get("/{report_id}/entries/{ordinal}/events", response_model=ReviewEventPage)
async def events(
    report_id: UUID,
    ordinal: int,
    request: Request,
    resolver: Resolver,
    repository: Repository,
    cursor: int | None = None,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        repository,
        lambda repo, who, trace: repo.events(who, report_id, ordinal, cursor),
    )


@router.post("/{report_id}/entries/{ordinal}", response_model=ReviewReceipt)
async def act(
    report_id: UUID,
    ordinal: int,
    input: SubmitReview,
    request: Request,
    resolver: Resolver,
    repository: Repository,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        repository,
        lambda repo, who, trace: repo.act(who, report_id, ordinal, input, trace),
    )
