"""Production composition: durable merchant checks never submit another refund."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import StringIO
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.commerce.aftersales import AfterSaleAction, AfterSaleInput
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.commerce.refund_notification_service import RefundNotificationService
from ecommerce_agent.commerce.refund_reviews import RefundReviewService
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleEventRow
from ecommerce_agent.infrastructure.payments import WechatPayOptions, WechatPayProvider
from tests.infrastructure.payments.test_wechatpay import keys, options, response, signed
from tests.integration.api.test_production_refund_notifications import _notification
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


@asynccontextmanager
async def _paused_worker(_: object, *, telemetry: object = None) -> AsyncIterator[None]:
    yield


class LostAcceptedResponse(httpx.AsyncBaseTransport):
    """Lose only a committed successful POST response, never silently skip the write."""

    def __init__(self, inner: httpx.ASGITransport, lose: bool) -> None:
        self.inner, self.lose = inner, lose

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        result = await self.inner.handle_async_request(request)
        if (
            self.lose
            and request.method == "POST"
            and request.url.path.endswith("/rechecks")
            and result.status_code == 202
        ):
            self.lose = False
            await result.aclose()
            raise httpx.ReadError("PRIVATE_UNKNOWN_RECHECK_RESPONSE", request=request)
        return result

    async def aclose(self) -> None:
        await self.inner.aclose()


@pytest.mark.parametrize(
    "remote,lost",
    [
        ("SUCCESS", False),
        ("SUCCESS", True),
        ("PROCESSING", False),
        ("MISSING", False),
        ("INVALID_AMOUNT", False),
    ],
)
async def test_merchant_refund_check_restarts_and_only_queries_original_trade(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    production_logs: StringIO,
    remote: str,
    lost: bool,
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    async with httpx.AsyncClient() as unused:
        provider_key = WechatPayProvider(unused, options).key
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), provider_key)
    payment_work = await payments.claim(provider_key)
    assert payment_work is not None and await payments.mark_submitted(payment_work)
    transaction_id = "42000000001234567890"
    await payments.apply(
        payment_work,
        ProviderSnapshot(
            "paid",
            payment.payment_id.hex,
            order.total_amount_minor,
            "CNY",
            transaction_id,
        ),
    )
    aftersales = PostgresAfterSaleRepository(factory)
    created = await aftersales.create(
        scope(MANAGER),
        order.order_id,
        AfterSaleInput(
            client_request_id=uuid4(),
            reason="PRIVATE_ORIGINAL_AFTERSALE_REASON",
        ),
        uuid4(),
        provider_key,
    )
    await aftersales.action(
        scope(MANAGER),
        created.case_id,
        AfterSaleAction(
            client_request_id=uuid4(),
            expected_version=created.version,
            action="approve",
            note="PRIVATE_ORIGINAL_APPROVAL",
        ),
        uuid4(),
        provider_key,
        True,
    )
    original = await aftersales.claim(provider_key)
    assert original is not None and await aftersales.mark_submitted(original)
    await aftersales.fail(original, "REFUND_REVIEW_REQUIRED")
    assert (await aftersales.get(scope(MANAGER), created.case_id)).case.status == "review"
    inventory = await purchases.inventory(scope(MANAGER), product_id)
    queries: list[str] = []
    payload: dict[str, object] = {
        "refund_id": "50000000001234567890",
        "out_refund_no": original.command.refund_no,
        "out_trade_no": payment.payment_id.hex,
        "transaction_id": transaction_id,
        "amount": {"total": order.total_amount_minor, "refund": order.total_amount_minor},
    }

    def channel(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", "Merchant verification attempted a refund submission"
        assert request.url.path == f"/v3/refund/domestic/refunds/{original.command.refund_no}"
        queries.append(request.url.path)
        if remote == "MISSING":
            return response(keys[1], {"code": "RESOURCE_NOT_EXISTS"}, 404)
        return response(
            keys[1],
            {
                **payload,
                "status": "PROCESSING" if remote == "PROCESSING" else "SUCCESS",
                "amount": {
                    "total": order.total_amount_minor + int(remote == "INVALID_AMOUNT"),
                    "refund": order.total_amount_minor,
                    "currency": "CNY",
                },
                "user_received_account": "PRIVATE_MANUAL_QUERY_ACCOUNT",
            },
        )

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
        tenant_id=MANAGER.tenant_id,
        customer_id=MANAGER.customer_id,
        subject=MANAGER.subject,
    )
    worker = RefundReviewService.worker
    monkeypatch.setattr(RefundReviewService, "worker", _paused_worker)
    monkeypatch.setattr(RefundNotificationService, "worker", _paused_worker)
    app = bootstrap.create_production_app(settings=settings)
    refund_path = f"/commerce/merchant/refunds/{original.command.refund_id}"
    post_path = refund_path + "/rechecks"
    request_id = str(uuid4())
    request_body = {"client_request_id": request_id, "reason": "  PRIVATE  MANUAL_CHECK_REASON  "}
    recovery_path = post_path + "/requests/" + request_id
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=LostAcceptedResponse(httpx.ASGITransport(app), lost),
            base_url="https://test",
        ) as client,
    ):
        raw = _notification(options, payload, "SUCCESS")
        notified = await client.post(
            "/payments/wechatpay/refund-notify", content=raw, headers=signed(keys[1], raw)
        )
        assert notified.status_code == 204
        listing = await client.get("/commerce/merchant/refunds", headers=headers)
        assert listing.status_code == 200, listing.text
        assert listing.headers["cache-control"] == "no-store"
        assert listing.json()["items"][0]["refund_id"] == str(original.command.refund_id)
        assert listing.json()["items"][0]["notification_pending"] == 1
        assert listing.json()["items"][0]["needs_attention"] is True
        products = listing.json()["items"][0]["products"]
        assert products and all(
            {"product_id", "sku", "name", "quantity", "images"} == set(p) for p in products
        )
        assert "PRIVATE_ORIGINAL_AFTERSALE_REASON" not in listing.text
        assert (
            await client.post(
                post_path,
                headers=headers,
                json={
                    **request_body,
                    "amount_minor": 1,
                },
            )
        ).status_code == 422
        assert (
            await client.post(
                post_path,
                headers=headers,
                json={
                    **request_body,
                    "reason": "hidden\ncontrol",
                },
            )
        ).status_code == 422

        async def oversized() -> AsyncIterator[bytes]:
            yield b"x" * 16000
            yield b"x" * 16769

        assert (
            await client.post(
                post_path,
                headers={**headers, "Content-Type": "application/json"},
                content=oversized(),
            )
        ).status_code == 413
        if lost:
            with pytest.raises(httpx.ReadError):
                await client.post(post_path, headers=headers, json=request_body)
        else:
            admitted = await client.post(post_path, headers=headers, json=request_body)
            assert admitted.status_code == 202, admitted.text
        recovered = await client.get(recovery_path, headers=headers)
        assert recovered.status_code == 200, recovered.text
        accepted = recovered.json()
        assert accepted["reason"] == "PRIVATE MANUAL_CHECK_REASON"
        assert accepted["status"] == "queued" and not queries
        replay = await client.post(post_path, headers=headers, json=request_body)
        assert replay.json() == accepted
        assert (
            await client.post(
                post_path,
                headers=headers,
                json={
                    **request_body,
                    "reason": "different request",
                },
            )
        ).status_code == 409
    monkeypatch.setattr(RefundReviewService, "worker", worker)
    restarted = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="https://test",
        ) as client,
    ):
        async with asyncio.timeout(25):
            while True:
                recovered = await client.get(recovery_path, headers=headers)
                assert recovered.status_code == 200, recovered.text
                outcome = recovered.json()
                if outcome["status"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.05)
        assert outcome["operation_id"] == accepted["operation_id"]
        assert outcome["client_request_id"] == request_id
        assert outcome["reason"] == accepted["reason"]
        expected = (
            "refunded"
            if remote == "SUCCESS"
            else ("failed" if remote == "INVALID_AMOUNT" else "unresolved")
        )
        assert outcome["outcome"] == expected
        assert (await client.post(post_path, headers=headers, json=request_body)).json() == outcome
        detail = await client.get(refund_path, headers=headers)
        assert detail.status_code == 200, detail.text
        assert len(detail.json()["rechecks"]) == 1
        assert detail.json()["notifications"][0]["hint"] == "succeeded"
        assert detail.json()["refund"]["state"] == (
            "succeeded" if remote == "SUCCESS" else "review"
        )
        assert "PRIVATE_NOTIFY_ACCOUNT" not in detail.text
        assert "PRIVATE_MANUAL_QUERY_ACCOUNT" not in detail.text
        assert "PRIVATE_ORIGINAL_AFTERSALE_REASON" not in detail.text
        assert (await client.get(f"/commerce/orders/{order.order_id}", headers=headers)).json()[
            "status"
        ] == ("refunded" if remote == "SUCCESS" else "refund_pending")
        for wrong in (
            harness.headers(
                tenant_id=FOREIGN.tenant_id,
                customer_id=FOREIGN.customer_id,
                subject=FOREIGN.subject,
            ),
            harness.headers(
                tenant_id=MANAGER.tenant_id, customer_id=uuid4(), subject=MANAGER.subject
            ),
            harness.headers(
                tenant_id=MANAGER.tenant_id,
                customer_id=MANAGER.customer_id,
                subject="wrong-subject",
            ),
        ):
            assert (await client.get(refund_path, headers=wrong)).status_code in {403, 404}
            assert (await client.get(recovery_path, headers=wrong)).status_code in {403, 404}
        assert len(queries) == 1
    assert await purchases.inventory(scope(MANAGER), product_id) == inventory
    async with factory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(AfterSaleEventRow)
            .where(
                AfterSaleEventRow.case_id == created.case_id,
                AfterSaleEventRow.action == "refund_succeeded",
            )
        )
        assert count == int(remote == "SUCCESS")
    assert not harness.model_inputs
    for private in (
        "PRIVATE MANUAL_CHECK_REASON",
        "PRIVATE_MANUAL_QUERY_ACCOUNT",
        "PRIVATE_ORIGINAL_AFTERSALE_REASON",
        "PRIVATE_ORIGINAL_APPROVAL",
        "PRIVATE_NOTIFY_ACCOUNT",
        "PRIVATE_UNKNOWN_RECHECK_RESPONSE",
    ):
        assert private not in production_logs.getvalue()
