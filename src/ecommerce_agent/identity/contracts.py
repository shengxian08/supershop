import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from ecommerce_agent.security.actor import ActorContext

type IdentityErrorCode = Literal[
    "REQUEST_FORBIDDEN",
    "INVALID_LOGIN",
    "SESSION_EXPIRED",
    "IDENTITY_CONFLICT",
    "CAPACITY_EXCEEDED",
    "STORAGE_UNAVAILABLE",
    "PROVIDER_UNAVAILABLE",
]


class IdentityError(Exception):
    def __init__(self, code: IdentityErrorCode) -> None:
        self.code = code
        super().__init__("Browser identity operation failed.")


def require_digest(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise IdentityError("INVALID_LOGIN")


@dataclass(frozen=True, slots=True, repr=False)
class PendingLoginInput:
    state_hash: str
    binding_hash: str
    code_verifier: str
    nonce_hash: str

    def __post_init__(self) -> None:
        for value in (self.state_hash, self.binding_hash, self.nonce_hash):
            require_digest(value)
        if (
            not isinstance(self.code_verifier, str)
            or re.fullmatch(
                r"[A-Za-z0-9._~-]{43,128}",
                self.code_verifier,
            )
            is None
        ):
            raise IdentityError("INVALID_LOGIN")


@dataclass(frozen=True, slots=True, repr=False)
class PendingLogin(PendingLoginInput):
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedLogin:
    actor: ActorContext
    issuer: str
    expires_at: datetime

    def __post_init__(self) -> None:
        if (
            not isinstance(self.actor, ActorContext)
            or not isinstance(self.actor.tenant_id, UUID)
            or not isinstance(self.actor.customer_id, UUID)
            or not isinstance(self.actor.subject, str)
            or not 1 <= len(self.actor.subject) <= 256
            or not self.actor.subject.strip()
            or any(unicodedata.category(c).startswith("C") for c in self.actor.subject)
            or not isinstance(self.issuer, str)
            or not 1 <= len(self.issuer) <= 512
            or not self.issuer.isascii()
            or any(c.isspace() for c in self.issuer)
            or type(self.expires_at) is not datetime
            or self.expires_at.tzinfo is None
        ):
            raise IdentityError("INVALID_LOGIN")
        valid = False
        try:
            parsed = urlsplit(self.issuer)
            _ = parsed.port
            valid = bool(
                parsed.scheme == "https"
                and parsed.hostname
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            pass
        if not valid:
            raise IdentityError("INVALID_LOGIN")


@dataclass(frozen=True, slots=True)
class BrowserSession:
    actor: ActorContext
    issuer: str
    csrf_hash: str = field(repr=False)
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class LoginStart:
    authorization_url: str
    binding: str


@dataclass(frozen=True, slots=True, repr=False)
class BrowserSessionContext:
    session: BrowserSession
    csrf_token: str


@dataclass(frozen=True, slots=True, repr=False)
class BrowserLoginResult:
    handle: str
    context: BrowserSessionContext
