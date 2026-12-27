from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_reconciliation_service
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.commerce.reconciliations import (
    EntryFilter,
    ReconciliationConfig,
    ReconciliationDetail,
    ReconciliationEntryPage,
    ReconciliationPage,
    ReconciliationRepository,
    ReconciliationService,
    SubmitReconciliation,
)
from ecommerce_agent.commerce.trade_bills import BillError

router = APIRouter(prefix="/commerce/merchant/reconciliations", tags=["Merchant trade bills"])
type Service = Annotated[ReconciliationService | None, Depends(get_reconciliation_service)]


async def _call(
    request: Request,
    resolver: Resolver,
    service: Service,
    operation: Callable[[ReconciliationRepository, PurchaseScope, UUID], Awaitable[BaseModel]],
    *,
    status: int = 200,
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if service is None:
            raise BillError("BILL_STORAGE_UNAVAILABLE")
        result = await operation(
            service.repository, scope(actor), request_telemetry(request).trace_id
        )
    except (PurchaseError, BillError) as error:
        error_status = (
            _ERRORS[error.code]
            if isinstance(error, PurchaseError)
            else {
                "BILL_CONFLICT": 409,
                "BILL_INVALID": 422,
                "BILL_CAPACITY": 429,
            }.get(error.code, 503)
        )
        return JSONResponse(
            status_code=error_status,
            content={
                "error": {
                    "code": error.code,
                    "message": "Trade bill operation could not be completed.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        result.model_dump(mode="json"), status_code=status, headers={"Cache-Control": "no-store"}
    )


@router.get("/config", response_model=ReconciliationConfig)
async def config(request: Request, resolver: Resolver, service: Service) -> JSONResponse:
    return await _call(request, resolver, service, lambda repo, who, trace: repo.config(who))


@router.post("", response_model=ReconciliationDetail, status_code=202)
async def submit(
    body: SubmitReconciliation, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace: repo.submit(who, body, trace),
        status=202,
    )


@router.get("/requests/{client_request_id}", response_model=ReconciliationDetail)
async def recover(
    client_request_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.recover(who, client_request_id)
    )


@router.get("", response_model=ReconciliationPage)
async def reports(
    request: Request, resolver: Resolver, service: Service, cursor: UUID | None = None
) -> JSONResponse:
    return await _call(request, resolver, service, lambda repo, who, trace: repo.list(who, cursor))


@router.get("/{reconciliation_id}", response_model=ReconciliationDetail)
async def detail(
    reconciliation_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    return await _call(
        request, resolver, service, lambda repo, who, trace: repo.get(who, reconciliation_id)
    )


@router.get("/{reconciliation_id}/entries", response_model=ReconciliationEntryPage)
async def entries(
    reconciliation_id: UUID,
    request: Request,
    resolver: Resolver,
    service: Service,
    filter: EntryFilter = "differences",
    cursor: int | None = None,
) -> JSONResponse:
    return await _call(
        request,
        resolver,
        service,
        lambda repo, who, trace: repo.entries(who, reconciliation_id, filter, cursor),
    )
