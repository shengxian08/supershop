from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    BearerActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.api.identity import SESSION_COOKIE, BrowserActorResolver
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.identity.contracts import VerifiedLogin
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.infrastructure.database.browser_identity import PostgresBrowserIdentityStore
from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
    SqlAlchemyCatalogManagementRepository,
)
from ecommerce_agent.security.actor import ActorContext
from tests.api.test_app import AlwaysReadyProbe, RejectingTokenVerifier
from tests.integration.identity.test_browser_identity_service import ORIGIN, Provider
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def browser_client(
    migrated_postgres_url: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, Provider]]:
    owner = await seed_owner(migrated_postgres_url)
    provider = Provider(
        VerifiedLogin(
            ActorContext(owner.tenant_id, owner.customer_id, owner.subject),
            "https://issuer.example.test",
            datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    service = BrowserIdentityService(
        PostgresBrowserIdentityStore(factory), provider, origin=ORIGIN, csrf_key=b"k" * 32
    )
    app = create_http_app(app_name="Browser Identity Test", production_safe=True)
    install_api_dependencies(
        app,
        ApiDependencies(
            agent_chat_service=cast(AgentChatService, object()),
            actor_resolver=BrowserActorResolver(
                BearerActorResolver(RejectingTokenVerifier()), service
            ),
            readiness_probe=AlwaysReadyProbe(),
            browser_identity_service=service,
            catalog_management_service=CatalogManagementService(
                SqlAlchemyCatalogManagementRepository(factory)
            ),
        ),
    )
    await change_catalog_access(
        factory,
        tenant_id=owner.tenant_id,
        customer_id=owner.customer_id,
        actor_subject=owner.subject,
        role="catalog_manager",
        is_active=True,
        reason="explicit HTTP integration fixture grant",
    )
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as client:
            yield client, provider
    finally:
        await engine.dispose()


async def login(client: httpx.AsyncClient, provider: Provider) -> httpx.Response:
    started = await client.post("/auth/login", headers={"Origin": ORIGIN})
    assert started.status_code == 303, started.text
    assert started.headers["location"].startswith("https://issuer.example.test/authorize?")
    return await client.get(
        "/auth/callback", params={"state": provider.parameters["state"], "code": "test-code"}
    )


async def test_cookie_login_can_write_real_product_and_logout_revokes_previous_handle(
    browser_client: tuple[httpx.AsyncClient, Provider],
) -> None:
    client, provider = browser_client
    anonymous = await client.get("/auth/session")
    assert anonymous.json() == {"authenticated": False, "login_available": True}
    callback = await login(client, provider)
    assert callback.status_code == 303, callback.text
    assert callback.headers["location"] == "/app"
    assert callback.headers["cache-control"] == "no-store"
    assert callback.headers["referrer-policy"] == "no-referrer"
    session_cookie = next(
        v for v in callback.headers.get_list("set-cookie") if v.startswith(SESSION_COOKIE + "=")
    )
    assert all(
        flag in session_cookie.lower() for flag in ("secure", "httponly", "samesite=lax", "path=/")
    )
    assert "domain=" not in session_cookie.lower()
    current = await client.get("/auth/session")
    profile = current.json()
    assert profile["authenticated"] is True
    assert profile["subject"] == provider.login.actor.subject
    assert "access_token" not in current.text and "id_token" not in current.text
    csrf = profile["csrf_token"]
    body = {
        "client_request_id": str(uuid4()),
        "sku": "COOKIE-PRODUCT",
        "name": "Cookie商品",
        "description": "正常登录写入",
        "price_minor": 12500,
        "currency": "CNY",
    }
    written = await client.post(
        "/commerce/products", json=body, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}
    )
    assert written.status_code == 201, written.text
    handle = client.cookies.get(SESSION_COOKIE)
    assert handle
    logout = await client.post("/auth/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})
    assert logout.status_code == 204
    assert not client.cookies.get(SESSION_COOKIE)
    replay = await client.get(
        "/commerce/products", headers={"Cookie": f"{SESSION_COOKIE}={handle}"}
    )
    assert replay.status_code == 401
    assert (await client.get("/auth/session")).json()["authenticated"] is False


async def test_cookie_writes_require_origin_and_csrf_and_reject_mixed_credentials(
    browser_client: tuple[httpx.AsyncClient, Provider],
) -> None:
    client, provider = browser_client
    assert (await login(client, provider)).status_code == 303
    csrf = (await client.get("/auth/session")).json()["csrf_token"]
    body = {
        "client_request_id": str(uuid4()),
        "sku": "CSRF-PRODUCT",
        "name": "商品",
        "description": "说明",
        "price_minor": 100,
        "currency": "CNY",
    }
    for headers in (
        {},
        {"Origin": "https://evil.example.test", "X-CSRF-Token": csrf},
        {"Origin": ORIGIN},
        {"Origin": ORIGIN, "X-CSRF-Token": "invalid"},
    ):
        response = await client.post("/commerce/products", json=body, headers=headers)
        assert response.status_code == 403, response.text
    assert (await client.get("/commerce/products")).json()["items"] == []
    mixed = await client.get("/commerce/products", headers={"Authorization": "Bearer arbitrary"})
    assert mixed.status_code == 401
    cookie = client.cookies.get(SESSION_COOKIE)
    duplicate = await client.get(
        "/commerce/products",
        headers={
            "Cookie": f"{SESSION_COOKIE}={cookie}; {SESSION_COOKIE}={cookie}",
        },
    )
    assert duplicate.status_code == 401
    assert (await client.get("/auth/session")).json()["authenticated"] is True


async def test_login_origin_and_callback_parameter_pollution_are_rejected(
    browser_client: tuple[httpx.AsyncClient, Provider],
) -> None:
    client, provider = browser_client
    assert (await client.post("/auth/login")).status_code == 403
    assert (
        await client.post("/auth/login", headers={"Origin": "https://evil.example.test"})
    ).status_code == 403
    started = await client.post("/auth/login", headers={"Origin": ORIGIN})
    assert started.status_code == 303
    state = provider.parameters["state"]
    duplicate = await client.get(
        "/auth/callback", params=[("state", state), ("state", state), ("code", "test-code")]
    )
    assert duplicate.status_code == 401
    assert provider.calls == 0
    # A rejected malformed request must not consume someone else's legitimate login.
    completed = await client.get("/auth/callback", params={"state": state, "code": "test-code"})
    assert completed.status_code == 303
    assert provider.calls == 1
    replay = await client.get("/auth/callback", params={"state": state, "code": "test-code"})
    assert replay.status_code == 401
    assert provider.calls == 1
