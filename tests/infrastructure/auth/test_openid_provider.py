import asyncio
import base64
import hashlib
import json
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.infrastructure.auth.jwt_verifier import JwtTokenVerifier
from ecommerce_agent.infrastructure.auth.openid_provider import (
    OpenIdAuthorizationProvider,
    OpenIdClientOptions,
)
from tests.infrastructure.auth.test_jwt_verifier import (
    AUDIENCE,
    CUSTOMER_ID,
    ISSUER,
    TENANT_ID,
    _jwk,
    _options,
    _response,
    _rsa_key,
    _token,
)

CLIENT_ID = "storefront-client"
NONCE = "n" * 43
STATE = "s" * 43
VERIFIER = "v" * 64
NONCE_HASH = hashlib.sha256(NONCE.encode()).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "id_subject,access_subject,actor_subject,accepted",
    [
        ("oidc-user", "oidc-user", "business-user", True),
        ("oidc-user", "different-oidc-user", "oidc-user", False),
        ("", "", "business-user", False),
        (None, None, "business-user", False),
    ],
    ids=["custom-actor", "mismatched-subjects", "empty-subject", "missing-subject"],
)
async def test_standard_subject_binding_is_independent_of_business_actor(
    id_subject: str | None,
    access_subject: str | None,
    actor_subject: str,
    accepted: bool,
) -> None:
    key = _rsa_key()
    identity = _token(key, aud=CLIENT_ID, nonce=NONCE, sub=id_subject)
    access = _token(key, sub=access_subject, actor_subject=actor_subject)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _response(200, json={
                "access_token": access, "id_token": identity, "token_type": "Bearer",
            })
        return _response(200, json={"keys": [_jwk(key)]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenIdAuthorizationProvider(
            client=client,
            options=options(),
            id_verifier=JwtTokenVerifier(client=client, options=_options(audience=CLIENT_ID)),
            access_verifier=JwtTokenVerifier(
                client=client, options=_options(subject_claim="actor_subject"),
            ),
        )
        if accepted:
            result = await provider.exchange(
                code="private-code", code_verifier=VERIFIER, nonce_hash=NONCE_HASH,
            )
            assert result.actor.subject == actor_subject
        else:
            with pytest.raises(IdentityError, match="Browser identity operation failed"):
                await provider.exchange(
                    code="private-code", code_verifier=VERIFIER, nonce_hash=NONCE_HASH,
                )


def options(**overrides: object) -> OpenIdClientOptions:
    return OpenIdClientOptions.model_validate(
        {
            "issuer": ISSUER,
            "client_id": CLIENT_ID,
            "client_secret": SecretStr("secret+with:chars"),
            "authorization_endpoint": ISSUER + "/authorize",
            "token_endpoint": ISSUER + "/token",
            "redirect_uri": "https://shop.example.test/auth/callback",
            **overrides,
        }
    )


@pytest.mark.asyncio
async def test_authorization_code_pkce_and_signed_identity_exchange() -> None:
    key = _rsa_key()
    access = _token(key)
    access_digest = hashlib.sha256(access.encode()).digest()
    access_hash = base64.urlsafe_b64encode(access_digest[:16]).rstrip(b"=").decode()
    identity = _token(key, aud=CLIENT_ID, nonce=NONCE, at_hash=access_hash)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/token":
            assert request.method == "POST"
            body = parse_qs(request.content.decode())
            assert body == {
                "grant_type": ["authorization_code"],
                "code": ["private-code"],
                "code_verifier": [VERIFIER],
                "redirect_uri": ["https://shop.example.test/auth/callback"],
            }
            basic = base64.b64decode(request.headers["authorization"].removeprefix("Basic "))
            assert basic.decode() == CLIENT_ID + ":secret%2Bwith%3Achars"
            return _response(
                200,
                json={
                    "access_token": access,
                    "id_token": identity,
                    "token_type": "Bearer",
                    "refresh_token": "discard-me",
                },
            )
        return _response(200, json={"keys": [_jwk(key)]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenIdAuthorizationProvider(
            client=client,
            options=options(),
            id_verifier=JwtTokenVerifier(client=client, options=_options(audience=CLIENT_ID)),
            access_verifier=JwtTokenVerifier(client=client, options=_options()),
        )
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        url = provider.authorization_url(state=STATE, nonce=NONCE, code_challenge=challenge)
        query = parse_qs(urlsplit(url).query)
        assert query == {
            "client_id": [CLIENT_ID],
            "response_type": ["code"],
            "scope": ["openid"],
            "redirect_uri": ["https://shop.example.test/auth/callback"],
            "state": [STATE],
            "nonce": [NONCE],
            "code_challenge": [challenge],
            "code_challenge_method": ["S256"],
        }
        assert "secret" not in url
        result = await provider.exchange(
            code="private-code", code_verifier=VERIFIER, nonce_hash=NONCE_HASH
        )
        assert result.actor.tenant_id == TENANT_ID
        assert result.actor.customer_id == CUSTOMER_ID
        assert result.actor.subject == "verified-subject"
        assert result.issuer == ISSUER
        assert sum(request.url.path == "/token" for request in requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claims",
    [
        {"nonce": "wrong-nonce"},
        {"nonce": None},
        {"sub": "different-subject"},
        {"aud": AUDIENCE},
        {"aud": [CLIENT_ID, "another"]},
        {"azp": "another"},
        {"at_hash": "wrong-hash"},
        {"iat": None},
        {"iss": "https://wrong.example.test"},
    ],
)
async def test_id_token_binding_failures_are_safe(claims: dict[str, object]) -> None:
    key = _rsa_key()
    identity = _token(key, **cast(Any, {"aud": CLIENT_ID, "nonce": NONCE, **claims}))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _response(
                200,
                json={"access_token": _token(key), "id_token": identity, "token_type": "Bearer"},
            )
        return _response(200, json={"keys": [_jwk(key)]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenIdAuthorizationProvider(
            client=client,
            options=options(),
            id_verifier=JwtTokenVerifier(client=client, options=_options(audience=CLIENT_ID)),
            access_verifier=JwtTokenVerifier(client=client, options=_options()),
        )
        with pytest.raises(IdentityError) as captured:
            await provider.exchange(
                code="private-code", code_verifier=VERIFIER, nonce_hash=NONCE_HASH
            )
    assert captured.value.code == "INVALID_LOGIN"
    assert captured.value.__context__ is None
    assert "private-code" not in str(captured.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,body",
    [
        (302, b"private-response"),
        (429, b"private-response"),
        (500, b"private-response"),
        (600, b"private-response"),
        (200, b"x" * 65537),
        (200, b'{"token_type":"Bearer","token_type":"Bearer"}'),
        (200, json.dumps({"token_type": "not-bearer", "access_token": "private"}).encode()),
    ],
    ids=["redirect", "rate-limit", "server", "status", "oversize", "duplicate", "token-type"],
)
async def test_token_http_boundaries_never_retry_or_expose_provider_body(
    status: int,
    body: bytes,
) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _response(
            status, content=body, headers={"location": "https://untrusted.example.test"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenIdAuthorizationProvider(
            client=client,
            options=options(),
            id_verifier=JwtTokenVerifier(client=client, options=_options(audience=CLIENT_ID)),
            access_verifier=JwtTokenVerifier(client=client, options=_options()),
        )
        with pytest.raises(IdentityError) as captured:
            await provider.exchange(
                code="private-code", code_verifier=VERIFIER, nonce_hash=NONCE_HASH
            )
    assert calls == 1
    assert captured.value.__context__ is None
    assert "private" not in str(captured.value)


@pytest.mark.asyncio
async def test_oidc_cancellation_propagates() -> None:
    entered = asyncio.Event()

    async def handler(_: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenIdAuthorizationProvider(
            client=client,
            options=options(),
            id_verifier=JwtTokenVerifier(client=client, options=_options(audience=CLIENT_ID)),
            access_verifier=JwtTokenVerifier(client=client, options=_options()),
        )
        task = asyncio.create_task(
            provider.exchange(code="private-code", code_verifier=VERIFIER, nonce_hash=NONCE_HASH)
        )
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.parametrize(
    "field,value",
    [
        ("issuer", "http://identity.example.test"),
        ("token_endpoint", "https://user:pass@identity.example.test/token"),
        ("authorization_endpoint", "https://identity.example.test/authorize?client_id=injected"),
        ("redirect_uri", "https://shop.example.test/auth/callback#fragment"),
        ("client_secret", ""),
    ],
)
def test_openid_configuration_is_fixed_and_fail_closed(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        options(**{field: value})
