from typing import Protocol

from ecommerce_agent.identity.contracts import (
    BrowserSession,
    PendingLogin,
    PendingLoginInput,
    VerifiedLogin,
)


class BrowserIdentityStore(Protocol):
    async def save_pending(self, challenge: PendingLoginInput) -> None: ...

    async def consume_pending(self, state_hash: str, binding_hash: str) -> PendingLogin: ...

    async def create_session(
        self,
        login: VerifiedLogin,
        session_hash: str,
        csrf_hash: str,
        *,
        replace_session_hash: str | None = None,
    ) -> BrowserSession: ...

    async def get_session(self, session_hash: str) -> BrowserSession: ...

    async def revoke_session(self, session_hash: str) -> None: ...

    async def cleanup_expired(self, *, limit: int = 500) -> int: ...


class AuthorizationProvider(Protocol):
    @property
    def issuer(self) -> str: ...

    def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str: ...

    async def exchange(
        self, *, code: str, code_verifier: str, nonce_hash: str,
    ) -> VerifiedLogin: ...
