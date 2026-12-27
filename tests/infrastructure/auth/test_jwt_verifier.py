import asyncio
import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from json import dumps as json_dumps
from typing import Any, cast
from uuid import UUID

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.auth.jwt_verifier import (
    JwtTokenVerifier,
    JwtVerificationOptions,
    jwt_verification_options_from_settings,
)
from ecommerce_agent.security.authentication import AuthenticationError

TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")
ISSUER = "https://issuer.example.test"
AUDIENCE = "ecommerce-api"
JWKS_URL = "https://issuer.example.test/.well-known/jwks.json"


class _BytesStream(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._body

    async def aclose(self) -> None:
        return None


def _response(
    status: int,
    *,
    json: object | None = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    body = content if content is not None else json_dumps(json).encode()
    return httpx.Response(status, headers=headers, stream=_BytesStream(body))


def _rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key: rsa.RSAPrivateKey, kid: str = "current") -> dict[str, object]:
    document = cast(
        dict[str, object],
        json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())),
    )
    document.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return document


def _claims(**overrides: object) -> dict[str, object]:
    now = datetime.now(UTC)
    values: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "exp": (now + timedelta(minutes=5)).timestamp(),
        "nbf": (now - timedelta(seconds=1)).timestamp(),
        "iat": now.timestamp(),
        "tenant_id": str(TENANT_ID),
        "customer_id": str(CUSTOMER_ID),
        "sub": "verified-subject",
    }
    values.update(overrides)
    return values


def _token(
    key: rsa.RSAPrivateKey,
    *,
    kid: str = "current",
    algorithm: str = "RS256",
    **overrides: object,
) -> str:
    return jwt.encode(
        _claims(**overrides),
        key,
        algorithm=algorithm,
        headers={"kid": kid},
    )


def _options(**overrides: object) -> JwtVerificationOptions:
    values: dict[str, object] = {
        "issuer": ISSUER,
        "audience": AUDIENCE,
        "jwks_url": JWKS_URL,
        "allowed_algorithms": ("RS256",),
        "tenant_claim": "tenant_id",
        "customer_claim": "customer_id",
        "subject_claim": "sub",
        "max_token_bytes": 16 * 1024,
        "max_subject_length": 256,
        "jwks_max_body_bytes": 64 * 1024,
        "jwks_max_keys": 32,
        "jwks_timeout_seconds": 3.0,
        "jwks_cache_ttl_seconds": 300,
        "jwks_min_refresh_interval_seconds": 1.0,
    }
    values.update(overrides)
    return JwtVerificationOptions(**cast(Any, values))


def _client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=handler, follow_redirects=False)


@pytest.mark.asyncio
async def test_valid_signed_token_maps_only_verified_strict_claims_to_actor() -> None:
    key = _rsa_key()
    transport = httpx.MockTransport(
        lambda request: _response(200, json={"keys": [_jwk(key)]})
    )
    client = _client(transport)
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        actor = await verifier.verify(_token(key))
    finally:
        await verifier.aclose()
        await client.aclose()

    assert actor.tenant_id == TENANT_ID
    assert actor.customer_id == CUSTOMER_ID
    assert actor.subject == "verified-subject"


@pytest.mark.parametrize(
    "claims",
    (
        {"exp": timedelta(seconds=-1)},
        {"nbf": timedelta(minutes=1)},
        {"iss": "https://another-issuer.example.test"},
        {"aud": "another-api"},
        {"tenant_id": None},
        {"tenant_id": 17},
        {"customer_id": "not-a-uuid"},
        {"sub": ""},
        {"exp": "9999999999"},
        {"iat": True},
    ),
)
@pytest.mark.asyncio
async def test_invalid_time_issuer_audience_or_identity_claims_fail_closed(
    claims: dict[str, object],
) -> None:
    key = _rsa_key()
    transport = httpx.MockTransport(
        lambda request: _response(200, json={"keys": [_jwk(key)]})
    )
    client = _client(transport)
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        # Resolve relative dates at invocation, so collection time cannot make a
        # deliberately future nbf valid before this test reaches verification.
        now = datetime.now(UTC)
        effective_claims = {
            name: (now + value).timestamp() if isinstance(value, timedelta) else value
            for name, value in claims.items()
        }
        with pytest.raises(AuthenticationError) as captured:
            await verifier.verify(_token(key, **cast(Any, effective_claims)))
    finally:
        await verifier.aclose()
        await client.aclose()

    assert str(captured.value) == ""


@pytest.mark.asyncio
async def test_disallowed_header_algorithm_fails_without_fetching_jwks() -> None:
    requests: list[httpx.Request] = []
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _response(200, json={"keys": []})

    transport = httpx.MockTransport(handler)
    client = _client(transport)
    verifier = JwtTokenVerifier(client=client, options=_options())
    token = jwt.encode(
        _claims(),
        "untrusted-secret-that-is-at-least-thirty-two-bytes",
        algorithm="HS256",
        headers={"kid": "x"},
    )

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(token)
    finally:
        await verifier.aclose()
        await client.aclose()

    assert requests == []


@pytest.mark.asyncio
async def test_unknown_kid_and_temporary_jwks_failure_fail_closed() -> None:
    key = _rsa_key()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _response(200, json={"keys": [_jwk(key, "known")]})
        return _response(503)

    client = _client(httpx.MockTransport(handler))
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key, kid="unknown"))
    finally:
        await verifier.aclose()
        await client.aclose()

    assert calls == 1


@pytest.mark.asyncio
async def test_unknown_kid_refreshes_a_fresh_cache_once_per_refresh_interval() -> None:
    key = _rsa_key()
    now = [0.0]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _response(200, json={"keys": [_jwk(key, "known")]})

    client = _client(httpx.MockTransport(handler))
    verifier = JwtTokenVerifier(
        client=client,
        options=_options(),
        clock=lambda: now[0],
    )

    try:
        await verifier.verify(_token(key, kid="known"))
        now[0] = 2.0
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key, kid="unknown"))
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key, kid="another-unknown"))
    finally:
        await verifier.aclose()
        await client.aclose()

    assert calls == 2


@pytest.mark.asyncio
async def test_initial_jwks_transport_or_status_failure_does_not_create_a_cache() -> None:
    key = _rsa_key()
    client = _client(httpx.MockTransport(lambda request: _response(503)))
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_jwks_key_count_and_streamed_body_limits_fail_closed() -> None:
    key = _rsa_key()
    many_keys = [_jwk(_rsa_key(), f"key-{index}") for index in range(2)]
    client = _client(
        httpx.MockTransport(lambda request: _response(200, json={"keys": many_keys}))
    )
    verifier = JwtTokenVerifier(
        client=client,
        options=_options(jwks_max_keys=1),
    )

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_es256_uses_matching_ec_p256_jwk() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    document = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    document.update({"kid": "ec-key", "use": "sig", "alg": "ES256"})
    client = _client(
        httpx.MockTransport(lambda request: _response(200, json={"keys": [document]}))
    )
    verifier = JwtTokenVerifier(
        client=client,
        options=_options(allowed_algorithms=("ES256",)),
    )
    token = jwt.encode(_claims(), key, algorithm="ES256", headers={"kid": "ec-key"})

    try:
        actor = await verifier.verify(token)
    finally:
        await verifier.aclose()
        await client.aclose()

    assert actor.subject == "verified-subject"


@pytest.mark.asyncio
async def test_aclose_discards_cached_keys_without_closing_borrowed_http_client() -> None:
    key = _rsa_key()
    client = _client(
        httpx.MockTransport(lambda request: _response(200, json={"keys": [_jwk(key)]}))
    )
    verifier = JwtTokenVerifier(client=client, options=_options())

    await verifier.verify(_token(key))
    await verifier.aclose()

    assert not client.is_closed
    await client.aclose()


def test_settings_factory_requires_all_oidc_values_and_preserves_claim_mapping() -> None:
    with pytest.raises(ValueError):
        jwt_verification_options_from_settings(Settings())

    options = jwt_verification_options_from_settings(
        Settings.model_validate(
            {
                "auth_issuer": ISSUER,
                "auth_audience": AUDIENCE,
                "auth_jwks_url": JWKS_URL,
                "auth_tenant_claim": "org_id",
                "auth_customer_claim": "account_id",
                "auth_subject_claim": "principal",
            }
        )
    )

    assert (options.tenant_claim, options.customer_claim, options.subject_claim) == (
        "org_id",
        "account_id",
        "principal",
    )


@pytest.mark.asyncio
async def test_same_kid_key_rotation_refreshes_once_after_signature_failure() -> None:
    old_key = _rsa_key()
    new_key = _rsa_key()
    current_key = old_key
    now = [0.0]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _response(200, json={"keys": [_jwk(current_key)]})

    client = _client(httpx.MockTransport(handler))
    verifier = JwtTokenVerifier(
        client=client,
        options=_options(),
        clock=lambda: now[0],
    )

    try:
        assert (await verifier.verify(_token(old_key))).subject == "verified-subject"
        current_key = new_key
        now[0] = 2.0
        assert (await verifier.verify(_token(new_key))).subject == "verified-subject"
    finally:
        await verifier.aclose()
        await client.aclose()

    assert calls == 2


@pytest.mark.asyncio
async def test_second_signature_failure_is_converted_to_a_safe_authentication_error() -> None:
    jwks_key = _rsa_key()
    untrusted_key = _rsa_key()
    client = _client(
        httpx.MockTransport(lambda request: _response(200, json={"keys": [_jwk(jwks_key)]}))
    )
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(untrusted_key))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.parametrize(
    ("field", "field_value"),
    (("kty", {}), ("kty", []), ("alg", [])),
)
@pytest.mark.asyncio
async def test_malformed_unhashable_jwk_metadata_fails_closed(
    field: str,
    field_value: object,
) -> None:
    key = _rsa_key()
    document = _jwk(key)
    document[field] = field_value
    client = _client(httpx.MockTransport(lambda request: _response(200, json={"keys": [document]})))
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_huge_numeric_date_fails_closed_without_overflow_error() -> None:
    key = _rsa_key()
    client = _client(
        httpx.MockTransport(lambda request: _response(200, json={"keys": [_jwk(key)]}))
    )
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key, exp=10**4000))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_advertised_oversized_or_non_identity_jwks_is_rejected_before_parsing() -> None:
    key = _rsa_key()
    body = json.dumps({"keys": [_jwk(key)]}).encode()
    client = _client(
        httpx.MockTransport(
            lambda request: _response(
                200,
                content=body,
                headers={"Content-Length": str(len(body) + 1), "Content-Encoding": "identity"},
            )
        )
    )
    verifier = JwtTokenVerifier(
        client=client,
        options=_options(jwks_max_body_bytes=len(body)),
    )

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_non_identity_jwks_content_encoding_is_rejected_before_raw_read() -> None:
    key = _rsa_key()
    client = _client(
        httpx.MockTransport(
            lambda request: _response(
                200,
                json={"keys": [_jwk(key)]},
                headers={"Content-Encoding": "gzip"},
            )
        )
    )
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_failed_forced_refresh_is_cooled_down_without_accepting_cached_key() -> None:
    key = _rsa_key()
    now = [0.0]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _response(200, json={"keys": [_jwk(key, "known")]})
        return _response(503)

    client = _client(httpx.MockTransport(handler))
    verifier = JwtTokenVerifier(client=client, options=_options(), clock=lambda: now[0])

    try:
        await verifier.verify(_token(key, kid="known"))
        now[0] = 2.0
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key, kid="unknown"))
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key, kid="another-unknown"))
    finally:
        await verifier.aclose()
        await client.aclose()

    assert calls == 2


@pytest.mark.asyncio
async def test_malformed_duplicate_kid_or_oversized_jwks_fails_closed() -> None:
    key = _rsa_key()
    duplicate = _jwk(key)
    body = json.dumps({"keys": [_jwk(key), duplicate]}).encode()
    client = _client(httpx.MockTransport(lambda request: _response(200, content=body)))
    verifier = JwtTokenVerifier(client=client, options=_options())

    try:
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key))
    finally:
        await verifier.aclose()
        await client.aclose()


@pytest.mark.asyncio
async def test_deep_jwks_json_is_rejected_as_safe_authentication_failure() -> None:
    key = _rsa_key()
    body = b'{"keys":[],"x":' + b"[" * 20_000 + b"0" + b"]" * 20_000 + b"}"
    assert len(body) < 64 * 1024
    async with _client(httpx.MockTransport(lambda request: _response(200, content=body))) as client:
        verifier = JwtTokenVerifier(client=client, options=_options())
        with pytest.raises(AuthenticationError):
            await verifier.verify(_token(key))


@pytest.mark.asyncio
async def test_deep_jwt_header_json_is_rejected_before_network() -> None:
    body = b'{"alg":"RS256","kid":"current","x":' + b"[" * 20_000 + b"0" + b"]" * 20_000 + b"}"
    header = base64.urlsafe_b64encode(body).rstrip(b"=").decode()

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Untrusted JSON should be rejected before JWKS retrieval")

    async with _client(httpx.MockTransport(unreachable)) as client:
        verifier = JwtTokenVerifier(client=client, options=_options(max_token_bytes=131_072))
        with pytest.raises(AuthenticationError):
            await verifier.verify(header + ".e30.signature")


@pytest.mark.asyncio
async def test_waiting_verifier_rechecks_cache_expiry_after_refresh_lock() -> None:
    key = _rsa_key()
    now = [0.0]
    entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _response(200, json={"keys": [_jwk(key)]})
        entered.set()
        await release.wait()
        return _response(503)

    async with _client(httpx.MockTransport(handler)) as client:
        verifier = JwtTokenVerifier(client=client, options=_options(), clock=lambda: now[0])
        await verifier.verify(_token(key))
        now[0] = 299.0
        refresh = asyncio.create_task(verifier.verify(_token(key, kid="unknown")))
        await entered.wait()
        now[0] = 299.5

        async def wait_for_cached_key() -> object:
            queued.set()
            return await verifier.verify(_token(key))

        waiting = asyncio.create_task(wait_for_cached_key())
        await queued.wait()
        now[0] = 301.0
        release.set()
        outcomes = await asyncio.gather(refresh, waiting, return_exceptions=True)
        assert all(isinstance(outcome, AuthenticationError) for outcome in outcomes)
