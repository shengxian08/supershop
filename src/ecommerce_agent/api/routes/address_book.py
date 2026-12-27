"""Authenticated private address books; receipts contain only operation metadata."""

from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import get_address_book
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.commerce.address_book import (
    AddressBook,
    AddressBookRepository,
    AddressChange,
    AddressError,
    AddressReceipt,
)
from ecommerce_agent.commerce.purchasing import PurchaseScope, scope

router = APIRouter(prefix="/commerce/addresses", tags=["Private address book"])
type Repository = Annotated[AddressBookRepository | None, Depends(get_address_book)]
_ERRORS = {
    "ADDRESS_FORBIDDEN": 403,
    "ADDRESS_NOT_FOUND": 404,
    "ADDRESS_BOOK_CHANGED": 409,
    "ADDRESS_REQUEST_CONFLICT": 409,
    "ADDRESS_CAPACITY": 429,
    "ADDRESS_STORAGE_UNAVAILABLE": 503,
}


async def _call(
    request: Request,
    resolver: Resolver,
    repository: AddressBookRepository | None,
    operation: Callable[
        [AddressBookRepository, PurchaseScope, UUID], Awaitable[AddressBook | AddressReceipt]
    ],
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if repository is None:
            raise AddressError("ADDRESS_STORAGE_UNAVAILABLE")
        result = await operation(repository, scope(actor), request_telemetry(request).trace_id)
    except AddressError as error:
        return JSONResponse(
            status_code=_ERRORS[error.code],
            content={
                "error": {
                    "code": error.code,
                    "message": "Address operation could not be completed.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        content=result.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@router.get("", response_model=AddressBook)
async def read(request: Request, resolver: Resolver, repository: Repository) -> JSONResponse:
    return await _call(request, resolver, repository, lambda repo, owner, trace: repo.read(owner))


@router.post("/changes", response_model=AddressReceipt)
async def change(
    body: AddressChange, request: Request, resolver: Resolver, repository: Repository
) -> JSONResponse:
    return await _call(
        request, resolver, repository, lambda repo, owner, trace: repo.change(owner, body, trace)
    )


@router.get("/receipts/{request_id}", response_model=AddressReceipt)
async def receipt(
    request_id: UUID, request: Request, resolver: Resolver, repository: Repository
) -> JSONResponse:
    return await _call(
        request, resolver, repository, lambda repo, owner, trace: repo.receipt(owner, request_id)
    )
