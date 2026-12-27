"""Explicit OIDC authorization-code client with bounded HTTPS and signed-token checks."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from typing import NoReturn
from urllib.parse import quote_plus, urlencode, urlsplit

import httpx
import jwt
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from ecommerce_agent.identity.contracts import (
    IdentityError,
    IdentityErrorCode,
    VerifiedLogin,
    require_digest,
)
from ecommerce_agent.infrastructure.auth.jwt_verifier import JwtTokenVerifier
from ecommerce_agent.security.authentication import AuthenticationError

_MAX_RESPONSE_BYTES = 65536
_MAX_TOKEN_BYTES = 16384


class OpenIdClientOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    issuer: str = Field(strict=True, max_length=512)
    client_id: str = Field(strict=True, min_length=1, max_length=256)
    client_secret: SecretStr = Field(repr=False)
    authorization_endpoint: str = Field(strict=True, max_length=2048)
    token_endpoint: str = Field(strict=True, max_length=2048)
    redirect_uri: str = Field(strict=True, max_length=2048)

    @field_validator("issuer", "authorization_endpoint", "token_endpoint", "redirect_uri")
    @classmethod
    def validate_url(cls, value: str) -> str:
        valid = False
        try:
            parsed = urlsplit(value)
            _ = parsed.port
            valid = bool(
                value.isascii()
                and not any(c.isspace() for c in value)
                and parsed.scheme == "https"
                and parsed.hostname
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            pass
        if not valid:
            raise ValueError("OIDC endpoints must be explicit HTTPS URLs.")
        return value

    @field_validator("client_id")
    @classmethod
    def validate_client(cls, value: str) -> str:
        if (
            not value.strip()
            or not value.isascii()
            or any(ord(c) < 33 or ord(c) > 126 for c in value)
        ):
            raise ValueError("Invalid OIDC client identifier.")
        return value

    @field_validator("client_secret")
    @classmethod
    def validate_secret(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if (
            not 1 <= len(raw) <= 4096
            or not raw.strip()
            or not raw.isascii()
            or any(ord(c) < 33 or ord(c) > 126 for c in raw)
        ):
            raise ValueError("Invalid OIDC client secret.")
        return value


def _reject() -> NoReturn:
    raise IdentityError("INVALID_LOGIN")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            _reject()
        value[key] = item
    return value


def _constant(_: str) -> NoReturn:
    _reject()


def _bounded_ascii(value: object, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= maximum
        or not value.isascii()
        or any(ord(c) < 33 or ord(c) > 126 for c in value)
    ):
        _reject()
    return value


def _random_parameter(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]{43,128}", value) is None:
        _reject()
    return value


class OpenIdAuthorizationProvider:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        options: OpenIdClientOptions,
        id_verifier: JwtTokenVerifier,
        access_verifier: JwtTokenVerifier,
    ) -> None:
        self._client = client
        self._options = options
        self._identity = id_verifier
        self._access = access_verifier

    @property
    def issuer(self) -> str:
        return self._options.issuer

    def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        return (
            self._options.authorization_endpoint
            + "?"
            + urlencode(
                {
                    "client_id": self._options.client_id,
                    "response_type": "code",
                    "scope": "openid",
                    "redirect_uri": self._options.redirect_uri,
                    "state": _random_parameter(state),
                    "nonce": _random_parameter(nonce),
                    "code_challenge": _random_parameter(code_challenge),
                    "code_challenge_method": "S256",
                }
            )
        )

    async def exchange(self, *, code: str, code_verifier: str, nonce_hash: str) -> VerifiedLogin:
        failure: IdentityErrorCode
        try:
            code = _bounded_ascii(code, 2048)
            require_digest(nonce_hash)
            if (
                not isinstance(code_verifier, str)
                or re.fullmatch(
                    r"[A-Za-z0-9._~-]{43,128}",
                    code_verifier,
                )
                is None
            ):
                _reject()
            async with asyncio.timeout(15):
                tokens = await self._token_response(code, code_verifier)
                return await self._validate_login(tokens, nonce_hash)
        except IdentityError as error:
            failure = error.code
        except AuthenticationError:
            failure = "INVALID_LOGIN"
        except (httpx.TransportError, TimeoutError):
            failure = "PROVIDER_UNAVAILABLE"
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError, OSError):
            failure = "INVALID_LOGIN"
        # Drop original JWT/HTTP response exceptions, which may hold credentials.
        raise IdentityError(failure)

    async def _token_response(self, code: str, verifier: str) -> dict[str, object]:
        auth = httpx.BasicAuth(
            quote_plus(self._options.client_id),
            quote_plus(self._options.client_secret.get_secret_value()),
        )
        async with self._client.stream(
            "POST",
            self._options.token_endpoint,
            auth=auth,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": self._options.redirect_uri,
            },
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            follow_redirects=False,
            timeout=httpx.Timeout(10, connect=3, pool=3),
        ) as response:
            if response.status_code != 200:
                raise IdentityError(
                    "INVALID_LOGIN"
                    if response.status_code in {400, 401}
                    else "PROVIDER_UNAVAILABLE"
                )
            for encoding in response.headers.get_list("content-encoding"):
                if encoding.strip().lower() != "identity":
                    _reject()
            media_type = response.headers.get("content-type", "application/json")
            if media_type.split(";", 1)[0].strip().lower() != "application/json":
                _reject()
            lengths = response.headers.get_list("content-length")
            expected: int | None = None
            if lengths:
                if (
                    len(lengths) != 1
                    or len(lengths[0]) > 8
                    or not lengths[0].isascii()
                    or not lengths[0].isdecimal()
                ):
                    _reject()
                expected = int(lengths[0])
                if expected > _MAX_RESPONSE_BYTES:
                    _reject()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                    _reject()
                body.extend(chunk)
            if expected is not None and expected != len(body):
                _reject()
        value: object = json.loads(
            bytes(body).decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_constant
        )
        if not isinstance(value, dict):
            _reject()
        return value

    async def _validate_login(self, tokens: dict[str, object], nonce_hash: str) -> VerifiedLogin:
        if _bounded_ascii(tokens.get("token_type"), 16).lower() != "bearer":
            _reject()
        access = _bounded_ascii(tokens.get("access_token"), _MAX_TOKEN_BYTES)
        identity = _bounded_ascii(tokens.get("id_token"), _MAX_TOKEN_BYTES)
        claims = await self._identity.verify_claims(identity)
        nonce = _bounded_ascii(claims.get("nonce"), 128)
        if not hmac.compare_digest(hashlib.sha256(nonce.encode()).hexdigest(), nonce_hash):
            _reject()
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud
        if not isinstance(audiences, list) or self._options.client_id not in audiences:
            _reject()
        azp = claims.get("azp")
        if (len(audiences) > 1 or azp is not None) and azp != self._options.client_id:
            _reject()
        if claims.get("iss") != self._options.issuer or type(claims.get("iat")) not in (int, float):
            _reject()
        actor = await self._access.verify(access)
        access_claims = await self._access.verify_claims(access)
        # The business actor claim may be configured independently of OIDC's sub.
        # Bind the two signed standard subjects before using that actor for access.
        identity_subject = _bounded_ascii(claims.get("sub"), 255)
        access_subject = _bounded_ascii(access_claims.get("sub"), 255)
        if (
            identity_subject != access_subject
            or access_claims.get("iss") != self._options.issuer
        ):
            _reject()
        if "at_hash" in claims:
            algorithm = jwt.get_unverified_header(identity)["alg"]
            hash_name = {
                "RS256": "sha256",
                "ES256": "sha256",
                "RS384": "sha384",
                "RS512": "sha512",
            }.get(algorithm)
            if hash_name is None:
                _reject()
            digest = hashlib.new(hash_name, access.encode()).digest()
            expected = base64.urlsafe_b64encode(digest[: len(digest) // 2]).rstrip(b"=").decode()
            if not hmac.compare_digest(_bounded_ascii(claims["at_hash"], 128), expected):
                _reject()
        expiries = [claims["exp"], access_claims["exp"]]
        if any(type(expiry) not in (int, float) for expiry in expiries):
            _reject()
        expires_at = min(datetime.fromtimestamp(float(str(expiry)), UTC) for expiry in expiries)
        return VerifiedLogin(actor, self._options.issuer, expires_at)
