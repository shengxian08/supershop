"""JWT/PG/app restart with signed synthetic WeChat callbacks and query replies."""

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import StringIO
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.commerce.refund_notification_service import RefundNotificationService
from ecommerce_agent.infrastructure.database.aftersales_models import (
    AfterSaleEventRow,
    AfterSaleRow,
    RefundRow,
)
from ecommerce_agent.infrastructure.database.refund_notification_models import RefundNotificationRow
from ecommerce_agent.infrastructure.payments import WechatPayOptions, WechatPayProvider
from tests.infrastructure.payments.test_wechatpay import keys, options, response, signed
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_payments import prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "keys", "options", "production_logs", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@asynccontextmanager
async def _paused_worker(
    service: RefundNotificationService, *, telemetry: object = None
) -> AsyncIterator[None]:
    yield


def _notification(options: WechatPayOptions, payload: dict[str, object], state: str) -> bytes:
    plaintext = {
        **payload,
        "mchid": options.mchid,
        "refund_status": state,
        "user_received_account": "PRIVATE_NOTIFY_ACCOUNT",
    }
    nonce = "0123456789ab"
    cipher = AESGCM(options.api_v3_key.get_secret_value().encode()).encrypt(
        nonce.encode(),
        json.dumps(plaintext).encode(),
        b"refund",
    )
    return json.dumps(
        {
            "id": uuid4().hex,
            "event_type": "REFUND." + state,
            "resource_type": "encrypt-resource",
            "resource": {
                "algorithm": "AEAD_AES_256_GCM",
                "original_type": "refund",
                "associated_data": "refund",
                "nonce": nonce,
                "ciphertext": base64.b64encode(cipher).decode(),
            },
        }
    ).encode()


@pytest.mark.parametrize("review", [False, True])
async def test_signed_notice_quick_ack_restart_query_only_recovery(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    production_logs: StringIO,
    review: bool,
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    posted: list[dict[str, object]] = []
    queries: list[str] = []
    transaction_id = "42000000001234567890"
    async with httpx.AsyncClient() as unused:
        provider_key = WechatPayProvider(unused, options).key
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), provider_key)
    payment_work = await payments.claim(provider_key)
    assert payment_work is not None and await payments.mark_submitted(payment_work)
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
    payload: dict[str, object] = {
        "refund_id": "50000000001234567890",
        "out_trade_no": payment.payment_id.hex,
        "transaction_id": transaction_id,
        "amount": {"total": order.total_amount_minor, "refund": order.total_amount_minor},
    }
    notify_url = "https://shop.example.com/payments/wechatpay/refund-notify"

    def channel(request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith("/v3/refund/domestic/refunds")
        if request.method == "GET":
            queries.append(request.url.path.rsplit("/", 1)[-1])
            if not posted:
                return response(keys[1], {"code": "RESOURCE_NOT_EXISTS"}, 404)
            state = "SUCCESS"
        else:
            assert request.method == "POST" and not posted
            body = json.loads(request.content)
            assert body["notify_url"] == notify_url
            assert body["transaction_id"] == transaction_id
            posted.append(body)
            payload["out_refund_no"] = body["out_refund_no"]
            state = "PROCESSING"
        return response(
            keys[1],
            {
                **payload,
                "status": state,
                "amount": {
                    "total": order.total_amount_minor,
                    "refund": order.total_amount_minor,
                    "currency": "CNY",
                },
                "user_received_account": "PRIVATE_QUERY_ACCOUNT",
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
        wechatpay_refund_notify_url=notify_url,
    )
    headers = harness.headers(
        tenant_id=MANAGER.tenant_id,
        customer_id=MANAGER.customer_id,
        subject=MANAGER.subject,
    )
    real_worker = RefundNotificationService.worker
    monkeypatch.setattr(RefundNotificationService, "worker", _paused_worker)
    app = bootstrap.create_production_app(settings=settings)
    notify_path = "/payments/wechatpay/refund-notify"
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="https://test",
        ) as client,
    ):
        created = await client.post(
            f"/commerce/orders/{order.order_id}/aftersales",
            json={"client_request_id": str(uuid4()), "reason": "PRIVATE_NOTICE_REASON"},
            headers=headers,
        )
        assert created.status_code == 202, created.text
        case_id = created.json()["case_id"]
        detail_path = f"/commerce/aftersales/{case_id}"
        approved = await client.post(
            f"/commerce/merchant/aftersales/{case_id}/actions",
            json={
                "client_request_id": str(uuid4()),
                "action": "approve",
                "expected_version": created.json()["result"]["case"]["version"],
                "note": "PRIVATE_NOTICE_APPROVAL",
            },
            headers=headers,
        )
        assert approved.status_code in {200, 202}, approved.text
        async with asyncio.timeout(20):
            while True:
                detail = (await client.get(detail_path, headers=headers)).json()
                if detail["case"]["status"] == "refund_processing":
                    break
                await asyncio.sleep(0.05)
        assert len(posted) == len(queries) == 1
        raw = _notification(options, payload, "SUCCESS")  # Documented callback has no currency.
        for _ in range(2):
            admitted = await client.post(notify_path, content=raw, headers=signed(keys[1], raw))
            assert admitted.status_code == 204, admitted.text
            assert admitted.content == b"" and admitted.headers["cache-control"] == "no-store"
        assert len(posted) == len(queries) == 1  # ACK performs zero external HTTP calls.
        invalid = await client.post(notify_path, content=raw)
        assert invalid.status_code == 400
        assert invalid.json() == {"code": "FAIL", "message": "Invalid notification."}
    inventory = await purchases.inventory(scope(MANAGER), product_id)
    async with factory.begin() as session:
        notices = list((await session.scalars(select(RefundNotificationRow))).all())
        assert len(notices) == 1 and notices[0].state == "pending"
        if review:
            await session.execute(
                update(AfterSaleRow)
                .where(AfterSaleRow.id == UUID(case_id))
                .values(status="review")
            )
            await session.execute(
                update(RefundRow)
                .where(RefundRow.case_id == UUID(case_id))
                .values(
                    state="review",
                    failure_code="REFUND_REVIEW_REQUIRED",
                )
            )
    monkeypatch.setattr(RefundNotificationService, "worker", real_worker)
    # Rotate only the new notification setting. Persisted refund command must keep original URL.
    restarted = bootstrap.create_production_app(
        settings=settings.model_copy(
            update={
                "wechatpay_refund_notify_url": "https://shop.example.com/rotated/refund-notify",
            }
        )
    )
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="https://test",
        ) as client,
    ):
        async with asyncio.timeout(20):
            while True:
                detail_response = await client.get(detail_path, headers=headers)
                if detail_response.json()["case"]["status"] == "refunded":
                    break
                await asyncio.sleep(0.05)
        assert detail_response.json()["case"]["order_status"] == "refunded"
        assert detail_response.json()["case"]["refund_state"] == "succeeded"
        assert "PRIVATE_QUERY_ACCOUNT" not in detail_response.text
        assert "PRIVATE_NOTIFY_ACCOUNT" not in detail_response.text
        assert (
            await client.post(notify_path, content=raw, headers=signed(keys[1], raw))
        ).status_code == 204
        late = _notification(options, payload, "CLOSED")
        assert (
            await client.post(notify_path, content=late, headers=signed(keys[1], late))
        ).status_code == 204
        async with asyncio.timeout(20):
            while True:
                async with factory() as session:
                    pending = await session.scalar(
                        select(func.count())
                        .select_from(
                            RefundNotificationRow,
                        )
                        .where(RefundNotificationRow.state == "pending")
                    )
                if pending == 0:
                    break
                await asyncio.sleep(0.05)
        assert (await client.get(detail_path, headers=headers)).json()["case"][
            "status"
        ] == "refunded"
        for wrong in (
            harness.headers(
                tenant_id=uuid4(), customer_id=MANAGER.customer_id, subject=MANAGER.subject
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
            assert (await client.get(detail_path, headers=wrong)).status_code in {403, 404}
    assert len(posted) == 1 and len(queries) in {2, 3}
    assert await purchases.inventory(scope(MANAGER), product_id) == inventory
    async with factory() as session:
        refund = await session.scalar(select(RefundRow).where(RefundRow.case_id == UUID(case_id)))
        assert refund is not None and refund.notify_url == notify_url
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AfterSaleEventRow)
                .where(
                    AfterSaleEventRow.case_id == UUID(case_id),
                    AfterSaleEventRow.action == "refund_succeeded",
                )
            )
            == 1
        )
    assert not harness.model_inputs
    for private in (
        "PRIVATE_NOTIFY_ACCOUNT",
        "PRIVATE_QUERY_ACCOUNT",
        "PRIVATE_NOTICE_REASON",
        "PRIVATE_NOTICE_APPROVAL",
    ):
        assert private not in production_logs.getvalue()
