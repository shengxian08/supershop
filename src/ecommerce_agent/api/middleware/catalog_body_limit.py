import asyncio

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_MAX_PRODUCT_BODY_BYTES = 32 * 1024


class CatalogBodyLimitMiddleware:
    """Bound product JSON before FastAPI parses it, including chunked bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") not in {"POST", "PUT", "PATCH"}
            or not scope.get("path", "").startswith(
                (
                    "/commerce/products",
                    "/commerce/image-jobs",
                    "/commerce/proposals",
                    "/commerce/image-proposals",
                    "/commerce/dispatch-proposals",
                    "/commerce/cart",
                    "/commerce/checkout",
                    "/commerce/addresses",
                    "/commerce/orders",
                    "/commerce/aftersales",
                    "/commerce/merchant/aftersales",
                    "/commerce/inventory",
                    "/commerce/merchant/orders",
                    "/commerce/merchant/payments",
                    "/commerce/merchant/refunds",
                    "/commerce/merchant/reconciliations",
                    "/commerce/merchant/reconciliation-reviews",
                )
            )
        ):
            await self._app(scope, receive, send)
            return
        payload = bytearray()
        too_large = False
        timed_out = False
        try:
            async with asyncio.timeout(10):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    if len(payload) + len(chunk) > _MAX_PRODUCT_BODY_BYTES:
                        too_large = True
                        break
                    payload.extend(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            timed_out = True
        if too_large or timed_out:
            response = JSONResponse(
                status_code=413 if too_large else 408,
                content={
                    "status": "error",
                    "error": {
                        "code": "REQUEST_TOO_LARGE" if too_large else "REQUEST_TIMEOUT",
                        "message": "Request body exceeds the limit."
                        if too_large
                        else "Request body was not received in time.",
                    },
                },
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return
        delivered = False

        async def bounded_receive() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(payload), "more_body": False}
            return await receive()

        await self._app(scope, bounded_receive, send)
