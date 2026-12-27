import base64
import hashlib
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from pydantic import SecretStr

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from tests.integration.api.test_openai_agent_chat import JsonStream
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.sessions.test_session_store import seed_owner
from tests.test_production_bootstrap import production_settings

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ORIGIN = "https://shop.example.test"
ISSUER = "https://phase2a-issuer.example.test"


async def test_production_oidc_cookie_login_writes_catalog_and_survives_restart(
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    authorization: dict[str, list[str]] = {}
    token_calls = 0

    def token_handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        token_calls += 1
        assert str(request.url) == ISSUER + "/token"
        form = parse_qs(request.content.decode())
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(form["code_verifier"][0].encode()).digest()
        )
        assert challenge.rstrip(b"=").decode() == authorization["code_challenge"][0]
        assert form["redirect_uri"] == [ORIGIN + "/auth/callback"]
        now = datetime.now(UTC)
        identity = jwt.encode({
            "iss": ISSUER, "aud": "shop-browser", "sub": owner.subject,
            "iat": now.timestamp(), "exp": (now + timedelta(minutes=5)).timestamp(),
            "nonce": authorization["nonce"][0],
        }, harness.key, algorithm="RS256", headers={"kid": "phase2a-key"})
        access = harness.token(tenant_id=owner.tenant_id, customer_id=owner.customer_id,
                               subject=owner.subject)
        return httpx.Response(200, stream=JsonStream({
            "token_type": "Bearer", "access_token": access, "id_token": identity,
            "refresh_token": "private-refresh-token-discarded",
        }))

    def client_factory() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.MockTransport(token_handler))
        harness.clients.append(client)
        return client

    monkeypatch.setattr(bootstrap, "_build_oidc_http_client", client_factory)
    settings = production_settings(
        database_url=SecretStr(migrated_postgres_url), auth_issuer=ISSUER,
        auth_audience="phase2a-ecommerce", auth_jwks_url=ISSUER + "/jwks",
        auth_browser_client_id="shop-browser", auth_browser_client_secret=SecretStr("test-secret"),
        auth_browser_origin=ORIGIN, auth_browser_authorization_url=ISSUER + "/authorize",
        auth_browser_token_url=ISSUER + "/token", auth_browser_csrf_key=SecretStr("a" * 64),
    )
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    try:
        app = bootstrap.create_production_app(settings=settings)
        async with app_lifespan(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url=ORIGIN,
        ) as client:
            started = await client.post("/auth/login", headers={"Origin": ORIGIN})
            assert started.status_code == 303, started.text
            authorization.update(parse_qs(urlsplit(started.headers["location"]).query))
            signed_in = await client.get("/auth/callback", params={
                "state": authorization["state"][0], "code": "private-code", "iss": ISSUER,
            })
            assert signed_in.status_code == 303, signed_in.text
            profile = (await client.get("/auth/session")).json()
            assert profile["authenticated"] is True
            assert profile["customer_id"] == str(owner.customer_id)
            # Login alone cannot grant merchant privileges.
            assert (await client.get("/commerce/products")).status_code == 403
            await change_catalog_access(
                factory, tenant_id=owner.tenant_id, customer_id=owner.customer_id,
                actor_subject=owner.subject, role="catalog_manager", is_active=True,
                reason="explicit production integration grant",
            )
            created = await client.post("/commerce/products", json={
                "client_request_id": str(uuid4()), "sku": "OIDC-PRODUCT", "name": "登录后商品",
                "description": "真实身份链路", "price_minor": 10000, "currency": "CNY",
            }, headers={"Origin": ORIGIN, "X-CSRF-Token": profile["csrf_token"]})
            assert created.status_code == 201, created.text
            # All new purchasing writes use the same cookie identity and CSRF gate.
            product_id = created.json()["product"]["product_id"]
            mutation_paths = (
                "/commerce/cart/items", "/commerce/checkout",
                f"/commerce/inventory/{product_id}/adjust",
                f"/commerce/orders/{uuid4()}/cancel",
                f"/commerce/orders/{uuid4()}/payment",
                f"/commerce/orders/{uuid4()}/payment/cancel",
                f"/commerce/merchant/orders/{uuid4()}/dispatch",
                f"/commerce/orders/{uuid4()}/receive",
                "/commerce/dispatch-proposals",
                f"/commerce/dispatch-proposals/{uuid4()}/confirm",
                f"/commerce/dispatch-proposals/{uuid4()}/reject",
                f"/commerce/merchant/payments/{uuid4()}/rechecks",
                f"/commerce/merchant/refunds/{uuid4()}/rechecks",
                "/commerce/merchant/reconciliations",
                f"/commerce/merchant/reconciliation-reviews/{uuid4()}/entries/1",
                f"/commerce/orders/{uuid4()}/aftersales",
                f"/commerce/aftersales/{uuid4()}/actions",
                f"/commerce/merchant/aftersales/{uuid4()}/actions",
            )
            from tests.integration.commerce.test_purchasing import address

            bodies: tuple[dict[str, object], ...] = (
                {"client_request_id": str(uuid4()), "expected_version": 0,
                 "product_id": product_id, "quantity": 1},
                {"client_request_id": str(uuid4()), "cart_version": 0,
                 "quote_digest": "a" * 64, "shipping": address().model_dump()},
                {"client_request_id": str(uuid4()), "expected_version": 0,
                 "delta": 1, "reason": "test"},
                {},
                {"client_request_id": str(uuid4())},
                {},
                {"client_request_id": str(uuid4()), "carrier": "顺丰", "tracking_number": "SF123"},
                {"client_request_id": str(uuid4()), "shipment_id": str(uuid4())},
                {"client_request_id": str(uuid4()), "input": {
                    "order_id": str(uuid4()), "carrier": "顺丰", "tracking_number": "SF123"}},
                {"digest": "a" * 64},
                {},
                {"client_request_id": str(uuid4()), "reason": "核对付款状态"},
                {"client_request_id": str(uuid4()), "reason": "核对原退款状态"},
                {"client_request_id": str(uuid4()), "bill_date": "2026-09-11", "reason": "日账单"},
                {"client_request_id": str(uuid4()), "expected_version": 0,
                 "action": "begin", "note": "核对差异"},
                {"client_request_id": str(uuid4()), "reason": "申请售后"},
                {"client_request_id": str(uuid4()), "expected_version": 1, "action": "withdraw"},
                {"client_request_id": str(uuid4()), "expected_version": 1,
                 "action": "approve", "note": "人工审核同意"},
            )
            for path, body in zip(mutation_paths, bodies, strict=True):
                assert (await client.post(path, json=body)).status_code == 403
                denied = await client.post(path, json=body, headers={
                    "Origin": "https://foreign.example.test",
                    "X-CSRF-Token": profile["csrf_token"],
                })
                assert denied.status_code == 403
            assert (await client.get("/commerce/cart")).status_code == 200
            cookies = client.cookies
        assert all(client.is_closed for client in harness.clients)
        restarted = bootstrap.create_production_app(settings=settings)
        async with app_lifespan(restarted), httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted), base_url=ORIGIN, cookies=cookies,
        ) as client:
            restored = await client.get("/auth/session")
            assert restored.json()["csrf_token"] == profile["csrf_token"]
            products = await client.get("/commerce/products")
            assert products.json()["items"][0]["sku"] == "OIDC-PRODUCT"
            assert token_calls == 1
            assert not harness.model_inputs
    finally:
        await engine.dispose()
