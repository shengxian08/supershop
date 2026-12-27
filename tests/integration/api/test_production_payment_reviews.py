import asyncio
import json
from io import StringIO
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.payments import WechatPayOptions, WechatPayProvider
from tests.infrastructure.payments.test_wechatpay import keys, options, response
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_payments import prepared
from tests.integration.commerce.test_purchasing import address
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "keys", "options", "production_logs", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize(
    "remote_state,outcome",
    [
        ("SUCCESS", "paid"),
        ("CLOSED", "closed"),
        ("NOTPAY", "unresolved"),
        ("UNVERIFIED", "failed"),
    ],
)
async def test_merchant_review_uses_signed_query_only_and_replays_after_restart(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    production_logs: StringIO,
    remote_state: str,
    outcome: str,
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    seen: list[tuple[str, str]] = []
    payment_id = uuid4()

    def channel(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        assert request.method == "GET"
        assert request.url.path == f"/v3/pay/transactions/out-trade-no/{payment_id.hex}"
        if remote_state == "UNVERIFIED":
            return httpx.Response(200, json={"trade_state": "SUCCESS"})
        return response(
            keys[1],
            {
                "appid": options.appid,
                "mchid": options.mchid,
                "out_trade_no": payment_id.hex,
                "trade_state": remote_state,
                "trade_type": "NATIVE",
                "transaction_id": "42000000009999123456",
                "amount": {"total": order.total_amount_minor, "currency": "CNY"},
                "payer": {"openid": "PRIVATE_REVIEW_PAYER"},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(channel)) as placeholder:
        provider_key = WechatPayProvider(placeholder, options).key
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), provider_key)
    payment_id = payment.payment_id
    work = await payments.claim(provider_key)
    assert work is not None and await payments.mark_submitted(work)
    await payments.apply(work, ProviderSnapshot("review", work.command.trade_no))
    before = await purchases.inventory(scope(MANAGER), product_id)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    monkeypatch.setattr(
        bootstrap,
        "_build_payment_http_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(channel),
        ),
    )
    settings = production_settings(
        database_url=SecretStr(migrated_postgres_url),
        auth_issuer="https://phase2a-issuer.example.test",
        auth_audience="phase2a-ecommerce",
        auth_jwks_url="https://phase2a-issuer.example.test/jwks",
        wechatpay_mchid=options.mchid,
        wechatpay_appid=options.appid,
        wechatpay_merchant_serial=options.merchant_serial,
        wechatpay_private_key_pem=options.private_key_pem,
        wechatpay_api_v3_key=options.api_v3_key,
        wechatpay_public_key_id=options.platform_public_key_id,
        wechatpay_public_key_pem=SecretStr(options.public_key_pem),
        wechatpay_notify_url=options.notify_url,
    )
    headers = harness.headers(
        tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject=MANAGER.subject
    )
    path = f"/commerce/merchant/payments/{payment_id}"
    body = {"client_request_id": str(uuid4()), "reason": "PRIVATE_REVIEW_REASON"}
    app = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="https://test",
            headers=headers,
        ) as client,
    ):
        page = await client.get("/commerce/merchant/payments")
        assert page.status_code == 200, page.text
        assert page.headers["cache-control"] == "no-store"
        assert page.json()["items"][0]["payment_id"] == str(payment_id)
        assert page.json()["items"][0]["provider_matches"] is True
        assert not seen
        assert (
            await client.post(path + "/rechecks", json={**body, "state": "paid"})
        ).status_code == 422
        assert (
            await client.post(
                path + "/rechecks",
                content=b"x" * 32769,
                headers={"Content-Type": "application/json"},
            )
        ).status_code == 413
        assert (
            await client.get(
                path,
                headers=harness.headers(
                    tenant_id=MANAGER.tenant_id,
                    customer_id=MANAGER.customer_id,
                    subject="wrong",
                ),
            )
        ).status_code == 403
        submitted = await client.post(path + "/rechecks", json=body)
        assert submitted.status_code == 202, submitted.text
        async with asyncio.timeout(15):
            while True:
                current = await client.get(path + "/rechecks/" + body["client_request_id"])
                assert current.status_code == 200, current.text
                result = current.json()
                if result["status"] not in {"queued", "running"}:
                    break
                await asyncio.sleep(0.05)
        assert result["status"] == ("failed" if outcome == "failed" else "succeeded")
        assert result["outcome"] == outcome
        details = (await client.get(path)).json()
        assert details["rechecks"][0] == result
        assert details["payment"]["state"] == {"paid": "paid", "closed": "expired"}.get(
            outcome, "review"
        )
        for private in ["code_url", "shipping", "payer", "PRIVATE_REVIEW_PAYER", address().phone]:
            assert private not in json.dumps(details, ensure_ascii=False)
    restarted = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="https://test",
            headers=headers,
        ) as client,
    ):
        assert (await client.post(path + "/rechecks", json=body)).json() == result
        assert (await client.get(path + "/rechecks/" + body["client_request_id"])).json() == result
    assert len(seen) == 1
    stock = await purchases.inventory(scope(MANAGER), product_id)
    if outcome == "paid":
        assert stock.on_hand == before.on_hand - 2 and stock.reserved == 0
    elif outcome == "closed":
        assert stock.on_hand == before.on_hand and stock.reserved == 0
    else:
        assert stock == before
    assert not harness.model_inputs
    logs = production_logs.getvalue()
    for private in [
        body["reason"],
        "PRIVATE_REVIEW_PAYER",
        address().phone,
        address().address_line,
    ]:
        assert private not in logs


async def test_payment_review_is_readable_but_cannot_query_without_configured_channel(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.integration.commerce.test_payments import PROVIDER

    _, payments, order, _ = await prepared(factory, service)
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    await payments.apply(work, ProviderSnapshot("review", work.command.trade_no))
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="https://test",
            headers=harness.headers(
                tenant_id=MANAGER.tenant_id,
                customer_id=MANAGER.customer_id,
                subject=MANAGER.subject,
            ),
        ) as client,
    ):
        page = await client.get("/commerce/merchant/payments")
        assert page.status_code == 200, page.text
        assert page.json()["items"][0]["provider_matches"] is False
        path = f"/commerce/merchant/payments/{payment.payment_id}"
        assert (await client.get(path)).status_code == 200
        denied = await client.post(
            path + "/rechecks",
            json={
                "client_request_id": str(uuid4()),
                "reason": "核对支付",
            },
        )
        assert denied.status_code == 503
        assert denied.json()["error"]["code"] == "PAYMENT_UNAVAILABLE"
        assert (await client.get(path)).json()["rechecks"] == []
