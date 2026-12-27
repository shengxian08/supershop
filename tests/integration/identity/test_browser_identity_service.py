import base64
import hashlib
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest

from ecommerce_agent.identity.contracts import IdentityError, VerifiedLogin
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.infrastructure.database.browser_identity import PostgresBrowserIdentityStore
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.security.actor import ActorContext
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ORIGIN = "https://shop.example.test"


class Provider:
    def __init__(self, login: VerifiedLogin) -> None:
        self.login = login
        self.parameters: dict[str, str] = {}
        self.calls = 0

    @property
    def issuer(self) -> str:
        return self.login.issuer

    def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        self.parameters = dict(state=state, nonce=nonce, code_challenge=code_challenge)
        return "https://issuer.example.test/authorize?" + urlencode(self.parameters)

    async def exchange(self, *, code: str, code_verifier: str, nonce_hash: str) -> VerifiedLogin:
        self.calls += 1
        assert code == "test-code"
        expected = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest())
        assert expected.rstrip(b"=").decode() == self.parameters["code_challenge"]
        assert nonce_hash == hashlib.sha256(self.parameters["nonce"].encode()).hexdigest()
        return self.login


async def test_login_orchestration_binds_browser_derives_csrf_and_rejects_replay(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    provider = Provider(
        VerifiedLogin(
            ActorContext(owner.tenant_id, owner.customer_id, owner.subject),
            "https://issuer.example.test",
            datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    store = PostgresBrowserIdentityStore(build_session_factory(engine))
    service = BrowserIdentityService(store, provider, origin=ORIGIN, csrf_key=b"k" * 32)
    try:
        started = await service.begin_login()
        assert len(started.binding) == 43
        assert started.binding not in started.authorization_url
        state = provider.parameters["state"]
        with pytest.raises(IdentityError):
            await service.complete_login(code="test-code", state=state, binding="x" * 43)
        assert provider.calls == 0
        logged_in = await service.complete_login(
            code="test-code", state=state, binding=started.binding
        )
        assert logged_in.handle not in repr(logged_in)
        current = await service.get_session(logged_in.handle)
        assert current.session.actor == provider.login.actor
        assert current.csrf_token == logged_in.context.csrf_token
        await service.verify_write(logged_in.handle, current.csrf_token)
        with pytest.raises(IdentityError) as captured:
            await service.verify_write(logged_in.handle, "x" * 43)
        assert captured.value.code == "REQUEST_FORBIDDEN"
        with pytest.raises(IdentityError):
            await service.complete_login(code="test-code", state=state, binding=started.binding)
        assert provider.calls == 1
        with pytest.raises(IdentityError):
            await service.logout(logged_in.handle, "x" * 43)
        assert await service.get_session(logged_in.handle)
        await service.logout(logged_in.handle, current.csrf_token)
        with pytest.raises(IdentityError):
            await service.get_session(logged_in.handle)
    finally:
        await engine.dispose()


async def test_csrf_secret_rotation_invalidates_existing_cookie_context(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    provider = Provider(
        VerifiedLogin(
            ActorContext(owner.tenant_id, owner.customer_id, owner.subject),
            "https://issuer.example.test",
            datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    store = PostgresBrowserIdentityStore(build_session_factory(engine))
    service = BrowserIdentityService(store, provider, origin=ORIGIN, csrf_key=b"k" * 32)
    try:
        started = await service.begin_login()
        logged_in = await service.complete_login(
            code="test-code", state=provider.parameters["state"], binding=started.binding
        )
        rotated = BrowserIdentityService(store, provider, origin=ORIGIN, csrf_key=b"z" * 32)
        with pytest.raises(IdentityError):
            await rotated.get_session(logged_in.handle)
        with pytest.raises(IdentityError):
            await rotated.verify_write(logged_in.handle, logged_in.context.csrf_token)
        assert await service.get_session(logged_in.handle)
    finally:
        await engine.dispose()
