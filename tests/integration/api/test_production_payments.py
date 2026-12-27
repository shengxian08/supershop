"""JWT -> durable PG worker -> signed Native HTTP -> verified webhook -> settlement."""

import asyncio
import base64
import json
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from sqlalchemy import func, select

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.payment_models import PaymentEventRow
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.payments import WechatPayOptions
from tests.infrastructure.payments.test_wechatpay import keys, options, response, signed
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.commerce.test_purchasing import address
from tests.integration.sessions.test_session_store import seed_owner
from tests.test_production_bootstrap import production_settings

__all__ = ["keys", "options"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_wechat_payment_unknown_create_restart_signed_notify_and_stock(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    posted: list[dict[str, object]] = []
    remote_state = "NOTPAY"

    def channel(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/pay/transactions/native":
            body = json.loads(request.content)
            posted.append(body)
            if len(posted) == 1:
                raise httpx.ReadError("PRIVATE_CHANNEL_UNKNOWN", request=request)
            return response(keys[1], {"code_url": "weixin://wxpay/bizpayurl/up?pr=official_shape"})
        assert request.method == "GET" and posted
        original = posted[0]
        return response(
            keys[1],
            {
                "appid": options.appid,
                "mchid": options.mchid,
                "out_trade_no": original["out_trade_no"],
                "trade_state": remote_state,
                "trade_type": "NATIVE",
                "transaction_id": "42000000001234567890",
                "amount": original["amount"],
                "payer": {"openid": "PRIVATE_PAYER_OPENID"},
            },
        )

    clients: list[httpx.AsyncClient] = []

    def channel_client() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.MockTransport(channel))
        clients.append(client)
        return client

    monkeypatch.setattr(bootstrap, "_build_payment_http_client", channel_client)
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
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    headers = harness.headers(
        tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject=owner.subject
    )

    async def wait_state(client: httpx.AsyncClient, path: str, state: str) -> dict[str, object]:
        async with asyncio.timeout(20):
            while True:
                result = await client.get(path)
                assert result.status_code == 200, result.text
                body = result.json()
                if body["state"] == state:
                    return dict(body)
                await asyncio.sleep(0.1)

    try:
        await change_catalog_access(
            factory,
            tenant_id=owner.tenant_id,
            customer_id=owner.customer_id,
            actor_subject=owner.subject,
            role="catalog_manager",
            is_active=True,
            reason="payment test",
        )
        app = bootstrap.create_production_app(settings=settings)
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://test", headers=headers
            ) as client,
        ):
            assert (await client.get("/commerce/payments/config")).json()["enabled"] is True
            created = await client.post(
                "/commerce/products",
                json={
                    "client_request_id": str(uuid4()),
                    "sku": "WX-HTTP",
                    "name": "微信购买商品",
                    "description": "真实业务测试",
                    "price_minor": 1234,
                    "currency": "CNY",
                },
            )
            assert created.status_code == 201, created.text
            product_id = created.json()["product"]["product_id"]
            assert (
                await client.post(
                    f"/commerce/products/{product_id}/publish",
                    json={"client_request_id": str(uuid4()), "expected_version": 1},
                )
            ).status_code == 200
            assert (
                await client.post(
                    f"/commerce/inventory/{product_id}/adjust",
                    json={
                        "client_request_id": str(uuid4()),
                        "expected_version": 0,
                        "delta": 5,
                        "reason": "PRIVATE_STOCK_REASON",
                    },
                )
            ).status_code == 200
            cart = (
                await client.post(
                    "/commerce/cart/items",
                    json={
                        "client_request_id": str(uuid4()),
                        "expected_version": 0,
                        "product_id": product_id,
                        "quantity": 1,
                    },
                )
            ).json()
            order = (
                await client.post(
                    "/commerce/checkout",
                    json={
                        "client_request_id": str(uuid4()),
                        "cart_version": cart["version"],
                        "quote_digest": cart["quote_digest"],
                        "shipping": address().model_dump(),
                    },
                )
            ).json()
            order_path = "/commerce/orders/" + order["order_id"]
            payment_path = order_path + "/payment"
            start_body = {"client_request_id": str(uuid4())}
            bad = await client.post(payment_path, json={**start_body, "amount_minor": 1})
            assert bad.status_code == 422
            start = await client.post(payment_path, json=start_body)
            assert start.status_code == 202, start.text
            assert start.json()["state"] == "creating"
            opened = await wait_state(client, payment_path, "open")
            assert opened["code_url"] == "weixin://wxpay/bizpayurl/up?pr=official_shape"
            assert len(posted) == 2 and posted[0] == posted[1]
            assert "shipping" not in posted[0] and "phone" not in posted[0]
            assert (await client.post(order_path + "/cancel")).json()["error"][
                "code"
            ] == "PAYMENT_IN_PROGRESS"
            assert (await client.post(payment_path, json=start_body)).json()[
                "payment_id"
            ] == opened["payment_id"]
        assert all(client.is_closed for client in clients)
        restarted = bootstrap.create_production_app(settings=settings)
        async with (
            app_lifespan(restarted),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(restarted), base_url="http://test", headers=headers
            ) as client,
        ):
            assert (await client.get(payment_path)).json()["payment_id"] == opened["payment_id"]
            assert (
                await client.post("/payments/wechatpay/notify", content=b"unsigned")
            ).status_code == 400
            assert (
                await client.post("/payments/wechatpay/notify", content=b"x" * (256 * 1024 + 1))
            ).status_code == 413
            transaction = {
                "appid": options.appid,
                "mchid": options.mchid,
                "out_trade_no": posted[0]["out_trade_no"],
                "trade_state": "SUCCESS",
                "trade_type": "NATIVE",
                "transaction_id": "42000000001234567890",
                "amount": posted[0]["amount"],
                "payer": {"openid": "PRIVATE_PAYER_OPENID"},
            }
            nonce, aad = "0123456789ab", "transaction"
            encrypted = AESGCM(options.api_v3_key.get_secret_value().encode()).encrypt(
                nonce.encode(), json.dumps(transaction).encode(), aad.encode()
            )
            raw = json.dumps(
                {
                    "id": "event-payment-success",
                    "event_type": "TRANSACTION.SUCCESS",
                    "resource_type": "encrypt-resource",
                    "resource": {
                        "algorithm": "AEAD_AES_256_GCM",
                        "original_type": "transaction",
                        "nonce": nonce,
                        "associated_data": aad,
                        "ciphertext": base64.b64encode(encrypted).decode(),
                    },
                }
            ).encode()
            remote_state = "SUCCESS"
            for _ in range(2):
                notified = await client.post(
                    "/payments/wechatpay/notify", content=raw, headers=signed(keys[1], raw)
                )
                assert notified.status_code == 200, notified.text
            paid = await wait_state(client, payment_path, "paid")
            assert paid["code_url"] is None and paid["amount_minor"] == 1234
            assert (await client.get(order_path)).json()["status"] == "paid"
            stock = (await client.get(f"/commerce/inventory/{product_id}")).json()
            assert (stock["on_hand"], stock["reserved"], stock["available"]) == (4, 0, 4)
            assert (await client.post(order_path + "/cancel")).status_code == 409
            assert len(posted) == 2
            merchant_path = "/commerce/merchant/orders/" + order["order_id"]
            listing = await client.get("/commerce/merchant/orders")
            assert listing.status_code == 200
            assert listing.json()["items"][0]["order_id"] == order["order_id"]
            assert "shipping" not in listing.text and "13800000000" not in listing.text
            details = await client.get(merchant_path)
            assert details.status_code == 200 and details.headers["cache-control"] == "no-store"
            assert details.json()["order"]["shipping"] == address().model_dump()
            dispatch_body = {
                "client_request_id": str(uuid4()),
                "carrier": "顺丰",
                "tracking_number": "SF-HTTP-123",
            }
            assert (
                await client.post(merchant_path + "/dispatch", content=b"x" * 32769)
            ).status_code == 413
            dispatched = await client.post(merchant_path + "/dispatch", json=dispatch_body)
            assert dispatched.status_code == 200, dispatched.text
            shipment = dispatched.json()["shipment"]
            assert shipment["source"] == "merchant_recorded"
            assert (await client.get(order_path)).json()["status"] == "shipped"
            wrong_headers = harness.headers(
                tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject="another-identity"
            )
            assert (
                await client.get(order_path + "/fulfillment", headers=wrong_headers)
            ).status_code == 404
            assert (await client.get(merchant_path, headers=wrong_headers)).status_code == 403
            receive_body = {
                "client_request_id": str(uuid4()),
                "shipment_id": shipment["shipment_id"],
            }
            received = await client.post(order_path + "/receive", json=receive_body)
            assert received.status_code == 200, received.text
            assert received.json()["shipment"]["source"] == "customer_confirmed"
            assert (await client.get(order_path)).json()["status"] == "delivered"
            assert (await client.get(f"/commerce/inventory/{product_id}")).json() == stock
        third = bootstrap.create_production_app(settings=settings)
        async with (
            app_lifespan(third),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(third), base_url="http://test", headers=headers
            ) as client,
        ):
            assert (await client.get(order_path + "/fulfillment")).json() == received.json()
            assert (
                await client.post(merchant_path + "/dispatch", json=dispatch_body)
            ).json() == received.json()
            assert (
                await client.post(order_path + "/receive", json=receive_body)
            ).json() == received.json()
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(PaymentEventRow)) == 1
        assert not harness.model_inputs
        for value in (
            "PRIVATE_CHANNEL_UNKNOWN",
            "PRIVATE_PAYER_OPENID",
            "PRIVATE_STOCK_REASON",
            "测试地址",
            "13800000000",
            "BEGIN PRIVATE KEY",
        ):
            assert value not in caplog.text
    finally:
        await engine.dispose()
