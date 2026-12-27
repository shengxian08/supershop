"""Real app/JWT/PG lifecycle with synthetic signed channel statements, never real funds."""

import asyncio
import hashlib
from datetime import UTC, datetime, time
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
from ecommerce_agent.commerce.reconciliations import SHANGHAI, ReconciliationService, bill_window
from ecommerce_agent.infrastructure.payments import WechatPayProvider
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayOptions
from tests.infrastructure.payments.test_wechatpay import keys, options, response
from tests.infrastructure.payments.test_wechatpay_bill_csv import row, statement
from tests.integration.api.test_production_refund_reviews import _paused_worker
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_payments import prepared
from tests.integration.modules.catalog.test_catalog_management import (
    FOREIGN,
    MANAGER,
    factory,
    service,
)
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "keys", "options", "production_logs", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("scenario", ["balanced", "amount", "foreign", "no_statement"])
async def test_signed_bill_restarts_and_preserves_money_and_private_data(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    production_logs: StringIO,
    scenario: str,
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    day = bill_window(datetime.now(UTC))[1]
    instant = datetime.combine(day, time(12, 30, 45), SHANGHAI)
    async with httpx.AsyncClient() as unused:
        provider = WechatPayProvider(unused, options)
        provider_key, account_key = provider.key, provider.account_key
    paid = await payments.start(
        scope(MANAGER), order.order_id, uuid4(), provider_key, account_key=account_key
    )
    work = await payments.claim(provider_key)
    assert work is not None
    await payments.apply(
        work,
        ProviderSnapshot(
            "paid",
            paid.payment_id.hex,
            order.total_amount_minor,
            "CNY",
            "4200000123456789",
            paid_at=instant,
        ),
    )
    stock = await purchases.inventory(scope(MANAGER), product_id)
    amount = "3.00" if scenario == "amount" else "2.00"
    csv = statement(
        [
            row(
                **{
                    "交易时间": instant.strftime("%Y-%m-%d %H:%M:%S"),
                    "交易类型": "NATIVE",
                    "公众账号ID": options.appid,
                    "商户订单号": paid.payment_id.hex,
                    "订单金额": amount,
                    "应结订单金额": amount,
                    "代金券金额": "0.00",
                }
            )
        ],
        totals=["1", amount, "0.00", "0.00", "0.05", amount, "0.00"],
    )
    calls = []

    def channel(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", "A bill check attempted money movement"
        calls.append(request.url.path)
        if request.url.path == "/v3/bill/tradebill":
            assert request.url.params["bill_date"] == str(day)
            if scenario == "no_statement":
                return response(keys[1], {"code": "NO_STATEMENT_EXIST"}, 400)
            return response(
                keys[1],
                {
                    "hash_type": "SHA1",
                    "hash_value": hashlib.sha1(csv).hexdigest(),
                    "download_url": "https://api.mch.weixin.qq.com/v3/billdownload/file?token=PRIVATE_BILL_TOKEN",
                },
            )
        assert request.url.path == "/v3/billdownload/file"
        return httpx.Response(200, content=csv)

    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    monkeypatch.setattr(
        bootstrap,
        "_build_payment_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(channel)),
    )
    merchant = FOREIGN if scenario == "foreign" else MANAGER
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
        wechatpay_bill_tenant_id=merchant.tenant_id,
    )
    headers = harness.headers(
        tenant_id=merchant.tenant_id, customer_id=merchant.customer_id, subject=merchant.subject
    )
    base = "/commerce/merchant/reconciliations"
    body = {
        "client_request_id": str(uuid4()),
        "bill_date": str(day),
        "reason": "PRIVATE_BILL_REASON",
    }
    recovery = base + "/requests/" + body["client_request_id"]
    worker = ReconciliationService.worker
    monkeypatch.setattr(ReconciliationService, "worker", _paused_worker)
    app = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="https://test",
        ) as client,
    ):
        config = await client.get(base + "/config", headers=headers)
        assert config.status_code == 200 and config.json()["enabled"]
        created = await client.post(base, headers=headers, json=body)
        assert created.status_code == 202, created.text
        assert created.json()["report"]["state"] == "queued" and not calls
        assert (await client.get(recovery, headers=headers)).json() == created.json()
        assert (await client.post(base, headers=headers, json=body)).json() == created.json()
        assert (
            await client.post(
                base, headers=headers, json={**body, "tenant_id": str(MANAGER.tenant_id)}
            )
        ).status_code == 422
        assert (await client.post(base, headers=headers, content=b"x" * 32769)).status_code == 413
    monkeypatch.setattr(ReconciliationService, "worker", worker)
    restarted = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="https://test",
        ) as client,
    ):
        async with asyncio.timeout(20):
            while True:
                result = await client.get(recovery, headers=headers)
                assert result.status_code == 200, result.text
                report = result.json()["report"]
                if report["state"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.05)
        assert result.headers["cache-control"] == "no-store"
        path = base + "/" + report["reconciliation_id"]
        entries = await client.get(path + "/entries?filter=all", headers=headers)
        assert entries.status_code == 200, entries.text
        if scenario == "foreign":
            assert report["state"] == "failed" and report["failure_code"] == "BILL_SCOPE_CONFLICT"
            assert report["total_count"] == 0 and result.json()["sha256"] is None
            assert entries.json()["items"] == [] and paid.payment_id.hex not in result.text
        else:
            assert report["state"] == "succeeded"
            assert report["outcome"] == ("balanced" if scenario == "balanced" else "differences")
            assert (
                entries.json()["items"][0]["issue"]
                == {
                    "balanced": "matched",
                    "amount": "amount_mismatch",
                    "no_statement": "missing_channel",
                }[scenario]
            )
            assert report["local_payment_minor"] == 200
        assert (await client.post(base, headers=headers, json=body)).json() == result.json()
        denied = harness.headers(
            tenant_id=merchant.tenant_id,
            customer_id=merchant.customer_id,
            subject="different-subject",
        )
        assert (await client.get(path, headers=denied)).status_code == 403
        for secret in (
            "never-retain-openid",
            "never-retain-bank",
            "never-retain-product",
            "never-retain-attach",
            "PRIVATE_BILL_TOKEN",
        ):
            assert secret not in result.text + entries.text + production_logs.getvalue()
    assert (await payments.get(scope(MANAGER), order.order_id, provider_key)).state == "paid"
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "paid"
    assert (await purchases.inventory(scope(MANAGER), product_id)).on_hand == stock.on_hand
    assert "PRIVATE_BILL_REASON" not in production_logs.getvalue()
