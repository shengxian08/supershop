"""Provider-neutral authentication contracts at the trusted API boundary."""

from typing import Protocol

from ecommerce_agent.security.actor import ActorContext


class AuthenticationError(Exception):
    """A deliberately detail-free token authentication failure."""


class TokenVerifier(Protocol):
    """Verifies a bearer token and maps verified claims to a trusted actor."""

    async def verify(self, token: str) -> ActorContext: ...
