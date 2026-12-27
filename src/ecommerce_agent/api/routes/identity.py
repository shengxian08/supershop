from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from ecommerce_agent.api.dependencies import get_browser_identity_service
from ecommerce_agent.api.identity import (
    LOGIN_COOKIE,
    SESSION_COOKIE,
    browser_cookie,
    csrf_header,
    require_origin,
)
from ecommerce_agent.api.middleware.request_context import set_request_actor
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.security.authentication import AuthenticationError

router = APIRouter(prefix="/auth", tags=["Browser identity"])
type Service = Annotated[BrowserIdentityService | None, Depends(get_browser_identity_service)]


def _session_cookie(service: BrowserIdentityService) -> tuple[str, bool]:
    name = getattr(service, "session_cookie_name", SESSION_COOKIE)
    secure = getattr(service, "cookie_secure", True)
    if not isinstance(name, str) or not name or not isinstance(secure, bool):
        raise IdentityError("PROVIDER_UNAVAILABLE")
    return name, secure


def _service(value: BrowserIdentityService | None) -> BrowserIdentityService:
    if value is None:
        raise IdentityError("PROVIDER_UNAVAILABLE")
    return value


def _cookie(request: Request, name: str) -> str | None:
    try:
        if request.headers.getlist("authorization"):
            raise AuthenticationError()
        return browser_cookie(request, name)
    except AuthenticationError:
        raise IdentityError("INVALID_LOGIN") from None


@router.post("/login", status_code=303)
async def login(request: Request, configured: Service) -> Response:
    service = _service(configured)
    session_name, _ = _session_cookie(service)
    require_origin(request, service)
    # Reject ambiguous existing cookies before issuing a new login challenge.
    _cookie(request, session_name)
    started = await service.begin_login()
    response = RedirectResponse(started.authorization_url, status_code=303)
    response.set_cookie(
        LOGIN_COOKIE,
        started.binding,
        max_age=300,
        secure=True,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/callback", status_code=303)
async def callback(request: Request, configured: Service) -> Response:
    service = _service(configured)
    session_name, session_secure = _session_cookie(service)
    if len(request.scope.get("query_string", b"")) > 4096:
        raise IdentityError("INVALID_LOGIN")
    pairs = request.query_params.multi_items()
    values = dict(pairs)
    if len(values) != len(pairs) or not set(values) <= {
        "state",
        "code",
        "iss",
        "session_state",
        "error",
        "error_description",
        "error_uri",
    }:
        raise IdentityError("INVALID_LOGIN")
    binding = _cookie(request, LOGIN_COOKIE)
    if "iss" in values and values["iss"] != service.issuer:
        raise IdentityError("INVALID_LOGIN")
    state = values.get("state")
    if binding is None or state is None:
        raise IdentityError("INVALID_LOGIN")
    if "error" in values:
        await service.abort_login(state=state, binding=binding)
        raise IdentityError("INVALID_LOGIN")
    code = values.get("code")
    if code is None:
        raise IdentityError("INVALID_LOGIN")
    result = await service.complete_login(
        code=code, state=state, binding=binding, previous_handle=_cookie(request, session_name)
    )
    set_request_actor(request, result.context.session.actor)
    response = RedirectResponse("/app", status_code=303)
    # A session cookie expires on browser exit; the database absolute deadline
    # remains authoritative even when browsers restore an old browser session.
    response.set_cookie(
        session_name,
        result.handle,
        secure=session_secure,
        httponly=True,
        samesite="lax",
        path="/",
    )
    response.delete_cookie(LOGIN_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
    return response


@router.get("/session")
async def session(request: Request, configured: Service) -> Response:
    if configured is None:
        return JSONResponse({"authenticated": False, "login_available": False})
    session_name, _ = _session_cookie(configured)
    handle = _cookie(request, session_name)
    if handle is None:
        return JSONResponse({"authenticated": False, "login_available": True})
    current = await configured.get_session(handle)
    actor = current.session.actor
    set_request_actor(request, actor)
    return JSONResponse(
        {
            "authenticated": True,
            "login_available": True,
            "tenant_id": str(actor.tenant_id),
            "customer_id": str(actor.customer_id),
            "subject": actor.subject,
            "expires_at": current.session.expires_at.isoformat(),
            "csrf_token": current.csrf_token,
        }
    )


@router.post("/logout", status_code=204)
async def logout(request: Request, configured: Service) -> Response:
    service = _service(configured)
    session_name, session_secure = _session_cookie(service)
    require_origin(request, service)
    handle = _cookie(request, session_name)
    if handle is not None:
        await service.logout(handle, csrf_header(request))
    response = Response(status_code=204)
    response.delete_cookie(
        session_name,
        secure=session_secure,
        httponly=True,
        samesite="lax",
        path="/",
    )
    response.delete_cookie(LOGIN_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
    return response
