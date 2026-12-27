"""Bounded, fail-closed JWT verification using an explicitly configured JWKS."""

import asyncio
import base64
import binascii
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Any, Final, cast
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import jwt

from ecommerce_agent.core.settings import Settings
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError

_SUPPORTED_ALGORITHMS: Final[frozenset[str]] = frozenset(
    {"RS256", "RS384", "RS512", "ES256"}
)
_MAX_CONTENT_LENGTH_DIGITS: Final[int] = 20


@dataclass(frozen=True, slots=True)
class JwtVerificationOptions:
    """Validated, non-secret configuration for one resource-server verifier."""

    issuer: str
    audience: str
    jwks_url: str
    allowed_algorithms: tuple[str, ...]
    tenant_claim: str
    customer_claim: str
    subject_claim: str
    max_token_bytes: int
    max_subject_length: int
    jwks_max_body_bytes: int
    jwks_max_keys: int
    jwks_timeout_seconds: float
    jwks_cache_ttl_seconds: int
    jwks_min_refresh_interval_seconds: float

    def __post_init__(self) -> None:
        _require_https_url(self.issuer)
        _require_https_url(self.jwks_url)
        _require_nonblank_string(self.audience)
        if (
            not self.allowed_algorithms
            or len(set(self.allowed_algorithms)) != len(self.allowed_algorithms)
            or not set(self.allowed_algorithms) <= _SUPPORTED_ALGORITHMS
        ):
            raise ValueError("allowed_algorithms must be a non-empty supported distinct set")
        if len({self.tenant_claim, self.customer_claim, self.subject_claim}) != 3:
            raise ValueError("claim names must be distinct")
        for claim_name in (self.tenant_claim, self.customer_claim, self.subject_claim):
            _require_nonblank_string(claim_name)
        for integer_value in (
            self.max_token_bytes,
            self.max_subject_length,
            self.jwks_max_body_bytes,
            self.jwks_max_keys,
            self.jwks_cache_ttl_seconds,
        ):
            if (
                isinstance(integer_value, bool)
                or not isinstance(integer_value, int)
                or integer_value <= 0
            ):
                raise ValueError("JWT bounds must be positive integers")
        for timeout_value in (
            self.jwks_timeout_seconds,
            self.jwks_min_refresh_interval_seconds,
        ):
            if (
                isinstance(timeout_value, bool)
                or not isinstance(timeout_value, (int, float))
                or not math.isfinite(timeout_value)
            ):
                raise ValueError("JWKS timeouts must be finite numbers")
            if timeout_value <= 0:
                raise ValueError("JWKS timeouts must be positive")


def jwt_verification_options_from_settings(settings: Settings) -> JwtVerificationOptions:
    """Build verifier options without constructing clients or contacting the network."""

    if (
        settings.auth_issuer is None
        or settings.auth_audience is None
        or settings.auth_jwks_url is None
    ):
        raise ValueError("OIDC issuer, audience, and JWKS URL are required")
    return JwtVerificationOptions(
        issuer=settings.auth_issuer,
        audience=settings.auth_audience,
        jwks_url=settings.auth_jwks_url,
        allowed_algorithms=settings.auth_allowed_algorithms,
        tenant_claim=settings.auth_tenant_claim,
        customer_claim=settings.auth_customer_claim,
        subject_claim=settings.auth_subject_claim,
        max_token_bytes=settings.auth_max_token_bytes,
        max_subject_length=settings.auth_max_subject_length,
        jwks_max_body_bytes=settings.auth_jwks_max_body_bytes,
        jwks_max_keys=settings.auth_jwks_max_keys,
        jwks_timeout_seconds=settings.auth_jwks_timeout_seconds,
        jwks_cache_ttl_seconds=settings.auth_jwks_cache_ttl_seconds,
        jwks_min_refresh_interval_seconds=settings.auth_jwks_min_refresh_interval_seconds,
    )


@dataclass(frozen=True, slots=True)
class _CachedJwks:
    keys_by_kid: Mapping[str, Mapping[str, object]]
    expires_at: float


class JwtTokenVerifier:
    """Verify signed tokens using a borrowed HTTPX client and bounded JWKS cache."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        options: JwtVerificationOptions,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._client = client
        self._options = options
        self._clock = clock
        self._cache: _CachedJwks | None = None
        self._refresh_lock = asyncio.Lock()
        self._last_refresh_attempt_at: float | None = None

    async def aclose(self) -> None:
        """Discard cached public keys; the injected HTTP client remains caller-owned."""

        async with self._refresh_lock:
            self._cache = None
            self._last_refresh_attempt_at = None

    async def verify(self, token: str) -> ActorContext:
        return _actor_from_claims(await self.verify_claims(token), self._options)

    async def verify_claims(self, token: str) -> Mapping[str, object]:
        """Return signed, issuer/audience/time-checked claims for trusted adapters.

        This is not an OIDC login validator: nonce, azp and identity binding remain
        the authorization client's responsibility. Bearer callers use verify().
        """
        header, unverified_claims = _parse_unverified_token(token, self._options.max_token_bytes)
        algorithm, kid = _validate_header(header, self._options.allowed_algorithms)
        _validate_unverified_registered_claims(unverified_claims, self._options)

        key = await self._key_for(
            kid=kid,
            algorithm=algorithm,
            force_refresh=False,
            refresh_unknown_kid=True,
        )
        try:
            claims = _decode_signed_token(
                token=token,
                key=key,
                algorithm=algorithm,
                options=self._options,
            )
        except jwt.InvalidSignatureError:
            refreshed_key = await self._key_for(
                kid=kid,
                algorithm=algorithm,
                force_refresh=True,
                refresh_unknown_kid=False,
            )
            try:
                claims = _decode_signed_token(
                    token=token,
                    key=refreshed_key,
                    algorithm=algorithm,
                    options=self._options,
                )
            except jwt.InvalidSignatureError:
                raise AuthenticationError() from None
        return claims

    async def _key_for(
        self,
        *,
        kid: str,
        algorithm: str,
        force_refresh: bool,
        refresh_unknown_kid: bool,
    ) -> object:
        async with self._refresh_lock:
            now = self._clock()
            cache = self._cache
            needs_initial_or_expiry_refresh = cache is None or now >= cache.expires_at
            needs_forced_refresh = force_refresh and self._refresh_allowed(now)
            if needs_initial_or_expiry_refresh:
                if not self._refresh_allowed(now):
                    raise AuthenticationError()
                await self._refresh(now)
                cache = self._cache
            elif needs_forced_refresh:
                await self._refresh(now)
                cache = self._cache
            if cache is None:
                raise AuthenticationError()
            jwk = cache.keys_by_kid.get(kid)
            if (
                jwk is None
                and refresh_unknown_kid
                and not needs_initial_or_expiry_refresh
                and self._refresh_allowed(now)
            ):
                await self._refresh(now)
                refreshed_cache = self._cache
                if refreshed_cache is None:
                    raise AuthenticationError()
                jwk = refreshed_cache.keys_by_kid.get(kid)
            if jwk is None:
                raise AuthenticationError()
            return _verification_key_from_jwk(jwk, algorithm)

    async def _refresh(self, now: float) -> None:
        self._last_refresh_attempt_at = now
        self._cache = await self._fetch_jwks(now)

    def _refresh_allowed(self, now: float) -> bool:
        previous = self._last_refresh_attempt_at
        return (
            previous is None
            or now - previous >= self._options.jwks_min_refresh_interval_seconds
        )

    async def _fetch_jwks(self, now: float) -> _CachedJwks:
        try:
            async with asyncio.timeout(self._options.jwks_timeout_seconds):
                async with self._client.stream(
                    "GET",
                    self._options.jwks_url,
                    headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                    follow_redirects=False,
                ) as response:
                    if response.is_redirect or response.status_code != 200:
                        raise AuthenticationError()
                    body = await _read_limited_body(response, self._options.jwks_max_body_bytes)
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, TimeoutError, ValueError, UnicodeError):
            raise AuthenticationError() from None
        return _parse_jwks(body, self._options, now)


async def _read_limited_body(response: httpx.Response, maximum: int) -> bytes:
    _require_identity_encoding(response.headers)
    advertised_length = _content_length(response.headers)
    if advertised_length is not None and advertised_length > maximum:
        raise AuthenticationError()
    accumulator = bytearray()
    sentinel = maximum + 1
    async for chunk in response.aiter_raw():
        remaining = sentinel - len(accumulator)
        if remaining <= 0:
            raise AuthenticationError()
        accumulator.extend(chunk[:remaining])
        if len(accumulator) == sentinel:
            raise AuthenticationError()
    return bytes(accumulator)


def _content_length(headers: httpx.Headers) -> int | None:
    values = headers.get_list("content-length")
    if not values:
        return None
    if len(set(values)) != 1:
        raise AuthenticationError()
    value = values[0]
    if (
        not value
        or len(value) > _MAX_CONTENT_LENGTH_DIGITS
        or not value.isascii()
        or not value.isdecimal()
    ):
        raise AuthenticationError()
    return int(value)


def _require_identity_encoding(headers: httpx.Headers) -> None:
    for value in headers.get_list("content-encoding"):
        if value.strip().lower() != "identity":
            raise AuthenticationError()


def _parse_jwks(body: bytes, options: JwtVerificationOptions, now: float) -> _CachedJwks:
    try:
        value = json.loads(body.decode("utf-8"), object_pairs_hook=_no_duplicate_object)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError):
        raise AuthenticationError() from None
    if not isinstance(value, dict):
        raise AuthenticationError()
    keys = value.get("keys")
    if not isinstance(keys, list) or not keys or len(keys) > options.jwks_max_keys:
        raise AuthenticationError()
    parsed: dict[str, Mapping[str, object]] = {}
    for candidate in keys:
        if not isinstance(candidate, dict):
            raise AuthenticationError()
        kid = candidate.get("kid")
        if type(kid) is not str or not kid or len(kid) > 128 or kid in parsed:
            raise AuthenticationError()
        _validate_jwk_metadata(candidate)
        parsed[kid] = candidate
    return _CachedJwks(
        keys_by_kid=parsed,
        expires_at=now + options.jwks_cache_ttl_seconds,
    )


def _no_duplicate_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _validate_jwk_metadata(jwk: Mapping[str, object]) -> None:
    kty = jwk.get("kty")
    if type(kty) is not str or kty not in {"RSA", "EC"}:
        raise AuthenticationError()
    use = jwk.get("use")
    if use is not None and use != "sig":
        raise AuthenticationError()
    key_ops = jwk.get("key_ops")
    if key_ops is not None:
        if not isinstance(key_ops, list) or not all(type(item) is str for item in key_ops):
            raise AuthenticationError()
        if "verify" not in key_ops:
            raise AuthenticationError()
    algorithm = jwk.get("alg")
    if (
        algorithm is not None
        and (type(algorithm) is not str or algorithm not in _SUPPORTED_ALGORITHMS)
    ):
        raise AuthenticationError()


def _verification_key_from_jwk(jwk: Mapping[str, object], algorithm: str) -> object:
    key_type = jwk.get("kty")
    key_algorithm = jwk.get("alg")
    if key_algorithm is not None and key_algorithm != algorithm:
        raise AuthenticationError()
    try:
        serialized = json.dumps(jwk)
        if algorithm.startswith("RS") and key_type == "RSA":
            return jwt.algorithms.RSAAlgorithm.from_jwk(serialized)
        if algorithm == "ES256" and key_type == "EC" and jwk.get("crv") == "P-256":
            return jwt.algorithms.ECAlgorithm.from_jwk(serialized)
    except (TypeError, ValueError, jwt.InvalidKeyError, RecursionError):
        raise AuthenticationError() from None
    raise AuthenticationError()


def _parse_unverified_token(
    token: str,
    max_token_bytes: int,
) -> tuple[Mapping[str, object], Mapping[str, object]]:
    if (
        type(token) is not str
        or not token
        or not token.isascii()
        or len(token.encode("ascii")) > max_token_bytes
        or token.count(".") != 2
    ):
        raise AuthenticationError()
    try:
        header = jwt.get_unverified_header(token)
        payload_part = token.split(".")[1]
        payload = json.loads(
            _decode_base64url(payload_part),
            object_pairs_hook=_no_duplicate_object,
        )
    except (ValueError, TypeError, jwt.DecodeError, binascii.Error, RecursionError):
        raise AuthenticationError() from None
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise AuthenticationError()
    return header, payload


def _decode_base64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _validate_header(
    header: Mapping[str, object],
    allowed_algorithms: tuple[str, ...],
) -> tuple[str, str]:
    algorithm = header.get("alg")
    kid = header.get("kid")
    critical = header.get("crit")
    if (
        type(algorithm) is not str
        or algorithm not in allowed_algorithms
        or type(kid) is not str
        or not kid
        or len(kid) > 128
        or critical is not None
    ):
        raise AuthenticationError()
    return algorithm, kid


def _validate_unverified_registered_claims(
    claims: Mapping[str, object],
    options: JwtVerificationOptions,
) -> None:
    _validate_numeric_date(claims, "exp", required=True)
    _validate_numeric_date(claims, "nbf", required=False)
    _validate_numeric_date(claims, "iat", required=False)
    issuer = claims.get("iss")
    if type(issuer) is not str or issuer != options.issuer:
        raise AuthenticationError()
    audience = claims.get("aud")
    if type(audience) is str:
        audiences = (audience,)
    elif (
        isinstance(audience, list)
        and audience
        and all(type(item) is str and item for item in audience)
    ):
        audiences = tuple(audience)
    else:
        raise AuthenticationError()
    if options.audience not in audiences:
        raise AuthenticationError()


def _validate_numeric_date(
    claims: Mapping[str, object],
    name: str,
    *,
    required: bool,
) -> None:
    if name not in claims:
        if required:
            raise AuthenticationError()
        return
    value = claims[name]
    if type(value) not in (int, float) or not isinstance(value, (int, float)):
        raise AuthenticationError()
    try:
        is_finite = math.isfinite(value)
    except OverflowError:
        raise AuthenticationError() from None
    if not is_finite:
        raise AuthenticationError()


def _decode_signed_token(
    *,
    token: str,
    key: object,
    algorithm: str,
    options: JwtVerificationOptions,
) -> Mapping[str, object]:
    try:
        claims = jwt.decode(
            token,
            key=cast(Any, key),
            algorithms=[algorithm],
            audience=options.audience,
            issuer=options.issuer,
            options={"require": ["exp", "iss", "aud"]},
        )
    except jwt.InvalidSignatureError:
        raise
    except (jwt.InvalidTokenError, TypeError, ValueError, RecursionError):
        raise AuthenticationError() from None
    if not isinstance(claims, dict):
        raise AuthenticationError()
    return claims


def _actor_from_claims(
    claims: Mapping[str, object],
    options: JwtVerificationOptions,
) -> ActorContext:
    _validate_unverified_registered_claims(claims, options)
    tenant_value = _strict_uuid_claim(claims.get(options.tenant_claim))
    customer_value = _strict_uuid_claim(claims.get(options.customer_claim))
    subject = claims.get(options.subject_claim)
    if (
        type(subject) is not str
        or not subject.strip()
        or len(subject) > options.max_subject_length
    ):
        raise AuthenticationError()
    return ActorContext(
        tenant_id=tenant_value,
        customer_id=customer_value,
        subject=subject,
    )


def _strict_uuid_claim(value: object) -> UUID:
    if type(value) is not str:
        raise AuthenticationError()
    try:
        return UUID(value)
    except ValueError:
        raise AuthenticationError() from None


def _require_nonblank_string(value: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError("value must be a nonblank string")


def _require_https_url(value: str) -> None:
    _require_nonblank_string(value)
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError("authentication endpoints must be HTTPS URLs without userinfo or fragment")
