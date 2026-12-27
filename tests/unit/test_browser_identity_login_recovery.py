import hashlib
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ecommerce_agent.identity.contracts import (
    BrowserSession,
    IdentityError,
    PendingLogin,
    VerifiedLogin,
)
from ecommerce_agent.identity.ports import AuthorizationProvider, BrowserIdentityStore
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.security.actor import ActorContext


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_handle", ["broken", "失效会话", "x" * 257])
async def test_valid_oidc_login_recovers_malformed_previous_session_cookie(
    previous_handle: str,
) -> None:
    now = datetime.now(UTC)
    actor = ActorContext(uuid4(), uuid4(), "verified-subject")
    login = VerifiedLogin(actor, "https://issuer.example.test", now + timedelta(hours=1))
    provider = Mock(spec=AuthorizationProvider)
    provider.exchange = AsyncMock(return_value=login)
    store = AsyncMock(spec=BrowserIdentityStore)
    store.consume_pending.return_value = PendingLogin(
        "a" * 64, "b" * 64, "v" * 64, "c" * 64, now + timedelta(minutes=5),
    )
    store.create_session.return_value = BrowserSession(
        actor, login.issuer, "d" * 64, now, login.expires_at,
    )
    service = BrowserIdentityService(
        store, provider, origin="https://shop.example.test", csrf_key=b"k" * 32,
    )
    result = await service.complete_login(
        code="valid-code", state="s" * 43, binding="b" * 43,
        previous_handle=previous_handle,
    )
    assert result.context.session.actor == actor
    assert len(result.handle) == len(result.context.csrf_token) == 43
    assert store.create_session.call_args.kwargs["replace_session_hash"] is None


@pytest.mark.asyncio
async def test_relogin_keeps_valid_previous_handle_rotation_and_strict_login_binding() -> None:
    now = datetime.now(UTC)
    actor = ActorContext(uuid4(), uuid4(), "verified-subject")
    login = VerifiedLogin(actor, "https://issuer.example.test", now + timedelta(hours=1))
    provider = Mock(spec=AuthorizationProvider)
    provider.exchange = AsyncMock(return_value=login)
    store = AsyncMock(spec=BrowserIdentityStore)
    store.consume_pending.return_value = PendingLogin(
        "a" * 64, "b" * 64, "v" * 64, "c" * 64, now + timedelta(minutes=5),
    )
    store.create_session.return_value = BrowserSession(
        actor, login.issuer, "d" * 64, now, login.expires_at,
    )
    service = BrowserIdentityService(
        store, provider, origin="https://shop.example.test", csrf_key=b"k" * 32,
    )
    previous = "p" * 43
    await service.complete_login(
        code="valid-code", state="s" * 43, binding="b" * 43, previous_handle=previous,
    )
    assert store.create_session.call_args.kwargs["replace_session_hash"] == hashlib.sha256(
        previous.encode("ascii"),
    ).hexdigest()
    store.consume_pending.reset_mock()
    with pytest.raises(IdentityError) as denied:
        await service.complete_login(code="valid-code", state="bad-state", binding="b" * 43)
    assert denied.value.code == "INVALID_LOGIN"
    store.consume_pending.assert_not_called()
