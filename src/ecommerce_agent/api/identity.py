"""Cookie extraction, origin/CSRF enforcement and safe identity error mapping."""

from dataclasses import dataclass

from fastapi import Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import BearerActorResolver
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError

SESSION_COOKIE = "__Host-ecommerce_session"
LOGIN_COOKIE = "__Host-ecommerce_login"


def browser_cookie(request: Request, name: str) -> str | None:
    lines = request.headers.getlist("cookie")
    if sum(len(line) for line in lines) > 8192:
        raise AuthenticationError()
    found: list[str] = []
    for line in lines:
        for part in line.split(";"):
            key, separator, value = part.strip().partition("=")
            if key == name:
                if not separator:
                    raise AuthenticationError()
                found.append(value)
    if len(found) > 1:
        raise AuthenticationError()
    return found[0] if found else None


def require_origin(request: Request, service: BrowserIdentityService) -> None:
    if request.headers.getlist("origin") != [service.origin]:
        raise IdentityError("REQUEST_FORBIDDEN")


def csrf_header(request: Request) -> str:
    values = request.headers.getlist("x-csrf-token")
    if len(values) != 1 or len(values[0]) != 43:
        raise IdentityError("REQUEST_FORBIDDEN")
    return values[0]


@dataclass(frozen=True, slots=True)
class BrowserActorResolver:
    bearer: BearerActorResolver
    browser: BrowserIdentityService

    async def resolve(self, request: Request) -> ActorContext:
        handle = browser_cookie(request, SESSION_COOKIE)
        if request.headers.getlist("authorization"):
            if handle is not None:
                raise AuthenticationError()
            return await self.bearer.resolve(request)
        if handle is None:
            raise AuthenticationError()
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            require_origin(request, self.browser)
            context = await self.browser.verify_write(handle, csrf_header(request))
        else:
            context = await self.browser.get_session(handle)
        return context.session.actor


async def identity_exception_handler(request: Request, error: Exception) -> JSONResponse:
    del request
    if not isinstance(error, IdentityError):
        raise TypeError("Expected IdentityError")
    status, code, message = {
        "INVALID_LOGIN": (
            401,
            "INVALID_LOGIN",
            "Login could not be verified. Please sign in again.",
        ),
        "SESSION_EXPIRED": (
            401,
            "SESSION_EXPIRED",
            "Your session has expired. Please sign in again.",
        ),
        "REQUEST_FORBIDDEN": (403, "REQUEST_FORBIDDEN", "Request origin or CSRF token is invalid."),
        "IDENTITY_CONFLICT": (
            403,
            "IDENTITY_CONFLICT",
            "Identity is not provisioned for this account.",
        ),
        "CAPACITY_EXCEEDED": (
            429,
            "IDENTITY_CAPACITY_EXCEEDED",
            "Sign-in capacity is temporarily full.",
        ),
        "STORAGE_UNAVAILABLE": (503, "IDENTITY_UNAVAILABLE", "Sign-in service is unavailable."),
        "PROVIDER_UNAVAILABLE": (503, "IDENTITY_UNAVAILABLE", "Sign-in service is unavailable."),
    }[error.code]
    return JSONResponse(
        status_code=status,
        content={
            "status": "error",
            "error": {
                "code": code,
                "message": message,
            },
        },
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
