import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from ecommerce_agent.api.dependencies import get_payment_service
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.payments import PaymentError, PaymentView, StartPayment
from ecommerce_agent.commerce.purchasing import scope

router = APIRouter(tags=["WeChat payments"])
type Service = Annotated[PaymentService | None, Depends(get_payment_service)]


def _error(error: PaymentError) -> JSONResponse:
    status = {
        "PAYMENT_NOT_FOUND": 404,
        "PAYMENT_CONFLICT": 409,
        "PAYMENT_INVALID": 409,
        "PAYMENT_AMOUNT_UNSUPPORTED": 422,
        "PAYMENT_VERIFICATION_FAILED": 400,
        "PAYMENT_REVIEW_REQUIRED": 409,
    }.get(error.code, 503)
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": error.code,
                "message": "Payment operation could not be completed.",
            }
        },
        headers={"Cache-Control": "no-store"},
    )


def _required(service: PaymentService | None) -> PaymentService:
    if service is None:
        raise PaymentError("PAYMENT_UNAVAILABLE")
    return service


@router.get("/commerce/payments/config")
async def configuration(request: Request, resolver: Resolver, service: Service) -> JSONResponse:
    await _actor(request, resolver)
    return JSONResponse(
        content={"enabled": service is not None, "provider": "wechatpay", "mode": "native"},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/commerce/orders/{order_id}/payment", response_model=PaymentView, status_code=202)
async def start(
    order_id: UUID, body: StartPayment, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        payments = _required(service)
        account_key = getattr(payments.provider, "account_key", None)
        account = {"account_key": account_key} if isinstance(account_key, str) else {}
        result = await payments.repository.start(
            scope(actor), order_id, body.client_request_id, payments.provider.key, **account
        )
    except PaymentError as error:
        return _error(error)
    return JSONResponse(
        result.model_dump(mode="json"), status_code=202, headers={"Cache-Control": "no-store"}
    )


@router.get("/commerce/orders/{order_id}/payment", response_model=PaymentView)
async def get(
    order_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        payments = _required(service)
        result = await payments.repository.get(scope(actor), order_id, payments.provider.key)
    except PaymentError as error:
        return _error(error)
    return JSONResponse(result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@router.post(
    "/commerce/orders/{order_id}/payment/cancel", response_model=PaymentView, status_code=202
)
async def cancel(
    order_id: UUID, request: Request, resolver: Resolver, service: Service
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        payments = _required(service)
        result = await payments.repository.cancel(scope(actor), order_id, payments.provider.key)
    except PaymentError as error:
        return _error(error)
    return JSONResponse(
        result.model_dump(mode="json"), status_code=202, headers={"Cache-Control": "no-store"}
    )


@router.post("/payments/wechatpay/notify")
async def notification(request: Request, service: Service) -> JSONResponse:
    try:
        payments = _required(service)
        raw = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 256 * 1024:
                    return JSONResponse(
                        {"code": "FAIL", "message": "Request too large."},
                        status_code=413,
                        headers={"Cache-Control": "no-store"},
                    )
                raw.extend(chunk)
        event = payments.provider.notification(bytes(raw), list(request.headers.items()))
        await payments.repository.notify(payments.provider.key, event)
    except (TimeoutError, ClientDisconnect):
        return JSONResponse(
            {"code": "FAIL", "message": "Incomplete request."},
            status_code=408,
            headers={"Cache-Control": "no-store"},
        )
    except PaymentError as error:
        return _error(error)
    return JSONResponse(
        {"code": "SUCCESS", "message": "Success"}, headers={"Cache-Control": "no-store"}
    )
