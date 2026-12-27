"""Bounded signed callback admission; never performs a payment-channel request."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from ecommerce_agent.api.dependencies import get_refund_notification_service
from ecommerce_agent.commerce.aftersales import RefundError
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.commerce.refund_notification_service import RefundNotificationService

router = APIRouter(tags=["WeChat refund notifications"])
type Service = Annotated[RefundNotificationService | None, Depends(get_refund_notification_service)]
_DEADLINE_SECONDS = 4.0


def _failure(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"code": "FAIL", "message": message},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/payments/wechatpay/refund-notify", status_code=204)
async def notification(request: Request, service: Service) -> Response:
    if service is None:
        return _failure(503, "Service unavailable.")
    try:
        async with asyncio.timeout(_DEADLINE_SECONDS):
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 256 * 1024:
                    return _failure(413, "Request too large.")
                raw.extend(chunk)
            event = await asyncio.to_thread(
                service.provider.notification, bytes(raw), list(request.headers.items())
            )
            await service.repository.notify(service.provider.key, event)
    except (TimeoutError, ClientDisconnect):
        return _failure(408, "Incomplete request.")
    except RefundError as error:
        if error.code == "REFUND_VERIFICATION_FAILED":
            return _failure(400, "Invalid notification.")
        return _failure(503, "Service unavailable.")
    except PurchaseError:
        return _failure(503, "Service unavailable.")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
