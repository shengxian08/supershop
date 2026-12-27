"""Bound browser login without exposing provider tokens or accepting client identities."""

import base64
import hashlib
import hmac
import re
import secrets
from contextlib import suppress
from urllib.parse import urlsplit

from ecommerce_agent.identity.contracts import (
    BrowserLoginResult,
    BrowserSessionContext,
    IdentityError,
    LoginStart,
    PendingLoginInput,
)
from ecommerce_agent.identity.ports import AuthorizationProvider, BrowserIdentityStore


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _opaque(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", value) is None:
        raise IdentityError("INVALID_LOGIN")
    return value


class BrowserIdentityService:
    def __init__(
        self,
        store: BrowserIdentityStore,
        provider: AuthorizationProvider,
        *,
        origin: str,
        csrf_key: bytes,
    ) -> None:
        if type(csrf_key) is not bytes or len(csrf_key) != 32:
            raise ValueError("A stable 32-byte browser CSRF key is required.")
        valid = False
        try:
            parsed = urlsplit(origin)
            _ = parsed.port
            valid = bool(
                parsed.scheme == "https"
                and parsed.hostname
                and not parsed.path
                and not parsed.query
                and not parsed.fragment
                and parsed.username is None
                and parsed.password is None
                and origin.isascii()
                and not any(c.isspace() for c in origin)
            )
        except (ValueError, TypeError):
            pass
        if not valid:
            raise ValueError("Browser origin must be a fixed HTTPS origin.")
        self.origin = origin
        self._key = csrf_key
        self._store = store
        self._provider = provider

    def _csrf(self, handle: str) -> str:
        value = hmac.digest(self._key, b"browser-csrf-v1:" + handle.encode("ascii"), "sha256")
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    @property
    def issuer(self) -> str:
        return self._provider.issuer

    async def begin_login(self) -> LoginStart:
        state, binding, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        url = self._provider.authorization_url(
            state=state,
            nonce=nonce,
            code_challenge=challenge.rstrip(b"=").decode(),
        )
        await self._store.save_pending(
            PendingLoginInput(
                _digest(state),
                _digest(binding),
                verifier,
                _digest(nonce),
            )
        )
        return LoginStart(url, binding)

    async def complete_login(
        self,
        *,
        code: str,
        state: str,
        binding: str,
        previous_handle: str | None = None,
    ) -> BrowserLoginResult:
        state_hash, binding_hash = _digest(_opaque(state)), _digest(_opaque(binding))
        previous_hash = None
        if previous_handle is not None:
            # A damaged old session cookie must not block a fresh, bound login.
            with suppress(IdentityError):
                previous_hash = _digest(_opaque(previous_handle))
        challenge = await self._store.consume_pending(state_hash, binding_hash)
        login = await self._provider.exchange(
            code=code,
            code_verifier=challenge.code_verifier,
            nonce_hash=challenge.nonce_hash,
        )
        handle = secrets.token_urlsafe(32)
        csrf = self._csrf(handle)
        session = await self._store.create_session(
            login, _digest(handle), _digest(csrf), replace_session_hash=previous_hash
        )
        return BrowserLoginResult(handle, BrowserSessionContext(session, csrf))

    async def abort_login(self, *, state: str, binding: str) -> None:
        await self._store.consume_pending(_digest(_opaque(state)), _digest(_opaque(binding)))

    async def get_session(self, handle: str) -> BrowserSessionContext:
        handle = _opaque(handle)
        session = await self._store.get_session(_digest(handle))
        csrf = self._csrf(handle)
        if not hmac.compare_digest(_digest(csrf), session.csrf_hash):
            raise IdentityError("SESSION_EXPIRED")
        return BrowserSessionContext(session, csrf)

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
        handle = _opaque(handle)
        # Also allow local logout after absolute expiry: the original CSRF token
        # still binds this browser, while an expired session is already unusable.
        if (
            not isinstance(csrf_token, str)
            or not csrf_token.isascii()
            or not hmac.compare_digest(self._csrf(handle), csrf_token)
        ):
            raise IdentityError("REQUEST_FORBIDDEN")
        await self._store.revoke_session(_digest(handle))
