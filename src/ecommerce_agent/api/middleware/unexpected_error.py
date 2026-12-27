from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ecommerce_agent.api.error_mapping import unexpected_exception_handler


class UnexpectedErrorSanitizingMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        response_started = False

        async def send_with_start_tracking(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self._app(scope, receive, send_with_start_tracking)
        except Exception as error:
            if response_started:
                raise
            request = Request(scope, receive=receive)
            response = await unexpected_exception_handler(request, error)
            await response(scope, receive, send_with_start_tracking)
