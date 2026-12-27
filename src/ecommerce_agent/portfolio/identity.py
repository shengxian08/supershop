"""Signed local identities for the isolated portfolio Demo."""

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import Request

from ecommerce_agent.api.identity import browser_cookie, csrf_header, require_origin
from ecommerce_agent.identity.contracts import (
    BrowserSession,
    BrowserSessionContext,
    IdentityError,
    LoginStart,
    VerifiedLogin,
)
from ecommerce_agent.identity.ports import BrowserIdentityStore
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER, PORTFOLIO_MERCHANT
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError

type PortfolioPersona = Literal["customer", "merchant"]


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


class PortfolioIdentityService(BrowserIdentityService):
    """BrowserIdentityService-compatible local adapter with a fixed actor allowlist."""

    issuer = "https://portfolio.demo.invalid"
    session_cookie_name = "portfolio_demo_session"
    cookie_secure = False

    def __init__(
        self,
        *,
        origin: str,
        key: bytes,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        store: BrowserIdentityStore | None = None,
    ) -> None:
        if (
            not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):[0-9]{2,5}", origin)
            or type(key) is not bytes
            or len(key) != 32
        ):
            raise ValueError("Portfolio identity requires a loopback origin and 32-byte key.")
        self.origin, self._portfolio_key, self._now = origin, key, now
        self._sessions: dict[str, datetime] = {}
        self._portfolio_store = store

    def use_store(self, store: BrowserIdentityStore) -> None:
        self._portfolio_store = store

    async def issue_session(self, persona: str, *, previous_handle: str | None = None) -> str:
        previous_hash = None
        if previous_handle is not None:
            try:
                await self.get_session(previous_handle)
            except IdentityError as error:
                if error.code != "SESSION_EXPIRED":
                    raise
            else:
                previous_hash = hashlib.sha256(previous_handle.encode("ascii")).hexdigest()
        handle = self.issue(persona)
        if self._portfolio_store is not None:
            try:
                context = self._session(handle)
                await self._portfolio_store.create_session(
                    VerifiedLogin(context.session.actor, self.issuer, context.session.expires_at),
                    hashlib.sha256(handle.encode("ascii")).hexdigest(),
                    context.session.csrf_hash,
                    replace_session_hash=previous_hash,
                )
            finally:
                self._sessions.pop(handle, None)
        elif previous_handle is not None and previous_hash is not None:
            self._sessions.pop(previous_handle, None)
        return handle

    def _sign(self, payload: str, purpose: bytes) -> str:
        return _b64(hmac.digest(self._portfolio_key, purpose + payload.encode("ascii"), "sha256"))

    def _csrf(self, handle: str) -> str:
        return self._sign(handle, b"portfolio-csrf-v1:")

    def issue(self, persona: str) -> str:
        if persona not in {"customer", "merchant"}:
            raise IdentityError("INVALID_LOGIN")
        now = self._now()
        self._sessions = {
            handle: deadline for handle, deadline in self._sessions.items() if deadline > now
        }
        expires_at = now + timedelta(hours=8)
        expires = int(expires_at.timestamp())
        payload = f"{persona}.{expires}.{secrets.token_urlsafe(12)}"
        handle = f"{payload}.{self._sign(payload, b'portfolio-session-v1:')}"
        self._sessions[handle] = expires_at
        return handle

    def _session(self, handle: str, *, require_registered: bool = True) -> BrowserSessionContext:
        if not isinstance(handle, str) or len(handle) > 256:
            raise IdentityError("SESSION_EXPIRED")
        parts = handle.split(".")
        if len(parts) != 4:
            raise IdentityError("SESSION_EXPIRED")
        persona, expires_text, nonce, signature = parts
        payload = ".".join(parts[:3])
        if (
            persona not in {"customer", "merchant"}
            or re.fullmatch(r"[0-9]{10}", expires_text) is None
            or re.fullmatch(r"[A-Za-z0-9_-]{16}", nonce) is None
            or re.fullmatch(r"[A-Za-z0-9_-]{43}", signature) is None
            or not hmac.compare_digest(signature, self._sign(payload, b"portfolio-session-v1:"))
        ):
            raise IdentityError("SESSION_EXPIRED")
        expires = datetime.fromtimestamp(int(expires_text), UTC)
        now = self._now()
        registered = self._sessions.get(handle)
        if (
            expires <= now
            or expires > now + timedelta(hours=8, minutes=1)
            or (
                require_registered
                and (registered is None or abs((registered - expires).total_seconds()) >= 1)
            )
        ):
            raise IdentityError("SESSION_EXPIRED")
        actor = PORTFOLIO_CUSTOMER if persona == "customer" else PORTFOLIO_MERCHANT
        csrf = self._csrf(handle)
        return BrowserSessionContext(
            BrowserSession(
                actor=actor,
                issuer=self.issuer,
                csrf_hash=hashlib.sha256(csrf.encode("ascii")).hexdigest(),
                created_at=expires - timedelta(hours=8),
                expires_at=expires,
            ),
            csrf,
        )

    async def begin_login(self) -> LoginStart:
        return LoginStart("/demo", secrets.token_urlsafe(32))

    async def get_session(self, handle: str) -> BrowserSessionContext:
        context = self._session(handle, require_registered=self._portfolio_store is None)
        if self._portfolio_store is None:
            return context
        stored = await self._portfolio_store.get_session(
            hashlib.sha256(handle.encode("ascii")).hexdigest()
        )
        if (
            stored.actor != context.session.actor
            or stored.issuer != self.issuer
            or stored.expires_at != context.session.expires_at
            or not hmac.compare_digest(stored.csrf_hash, context.session.csrf_hash)
        ):
            raise IdentityError("SESSION_EXPIRED")
        return BrowserSessionContext(stored, context.csrf_token)

    async def verify_write(self, handle: str, csrf_token: str) -> BrowserSessionContext:
        context = await self.get_session(handle)
        if (
            not isinstance(csrf_token, str)
            or not csrf_token.isascii()
            or not hmac.compare_digest(context.csrf_token, csrf_token)
        ):
            raise IdentityError("REQUEST_FORBIDDEN")
        return context

    async def logout(self, handle: str, csrf_token: str) -> None:
        await self.verify_write(handle, csrf_token)
        if self._portfolio_store is not None:
            await self._portfolio_store.revoke_session(
                hashlib.sha256(handle.encode("ascii")).hexdigest()
            )
        self._sessions.pop(handle, None)


class PortfolioActorResolver:
    def __init__(self, service: PortfolioIdentityService) -> None:
        self._service = service

    async def resolve(self, request: Request) -> ActorContext:
        if request.headers.getlist("authorization"):
            raise AuthenticationError()
        handle = browser_cookie(request, self._service.session_cookie_name)
        if handle is None:
            raise AuthenticationError()
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            require_origin(request, self._service)
            context = await self._service.verify_write(handle, csrf_header(request))
        else:
            context = await self._service.get_session(handle)
        return context.session.actor
