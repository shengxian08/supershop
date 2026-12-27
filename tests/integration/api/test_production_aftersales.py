"""Real JWT/HTTP/PG and refund provider with signed remote substitutes."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from io import StringIO
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.fulfillment import DispatchInput
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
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
    "shipped,restock,lost_response",
    [(False, True, False), (True, True, False), (True, False, False), (False, True, True)],
)
async def test_production_whole_order_aftersale_review_return_refund_and_replay(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    production_logs: StringIO,
    shipped: bool,
    restock: bool,
    lost_response: bool,
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    posted: list[dict[str, object]] = []
    queried: list[str] = []
    payment_id = uuid4()
    transaction_id = "42000000001234567890"

    def refund_result(refund_no: object) -> httpx.Response:
        return response(
            keys[1],
            {
                "refund_id": "50000000001234567890",
                "out_refund_no": refund_no,
                "out_trade_no": payment_id.hex,
                "transaction_id": transaction_id,
                "status": "SUCCESS",
                "amount": {
                    "total": order.total_amount_minor,
                    "refund": order.total_amount_minor,
                    "currency": "CNY",
                },
                "user_received_account": "PRIVATE_REFUND_ACCOUNT",
            },
        )

    def channel(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.path.startswith("/v3/refund/domestic/refunds/")
            queried.append(request.url.path.rsplit("/", 1)[-1])
            if posted:
                assert queried[-1] == posted[0]["out_refund_no"]
                return refund_result(queried[-1])
            return response(keys[1], {"code": "RESOURCE_NOT_EXISTS"}, 404)
        assert request.method == "POST"
        assert request.url.path == "/v3/refund/domestic/refunds"
        body = json.loads(request.content)
        posted.append(body)
        assert body == {
            "transaction_id": transaction_id,
            "out_refund_no": queried[0],
            "reason": "订单售后退款",
            "amount": {
                "refund": order.total_amount_minor,
                "total": order.total_amount_minor,
                "currency": "CNY",
            },
        }
        if lost_response:
            raise httpx.ReadError("PRIVATE_UNKNOWN_REFUND_RESPONSE", request=request)
        return refund_result(body["out_refund_no"])

    async with httpx.AsyncClient(transport=httpx.MockTransport(channel)) as unused:
        provider_key = WechatPayProvider(unused, options).key
    payment = await payments.start(scope(MANAGER), order.order_id, uuid4(), provider_key)
    payment_id = payment.payment_id
    work = await payments.claim(provider_key)
    assert work is not None and await payments.mark_submitted(work)
    await payments.apply(
        work,
        ProviderSnapshot(
            "paid",
            payment_id.hex,
            order.total_amount_minor,
            "CNY",
            transaction_id,
        ),
    )
    if shipped:
        await PostgresFulfillmentRepository(factory).dispatch(
            scope(MANAGER),
            order.order_id,
            DispatchInput(
                client_request_id=uuid4(), carrier="合成承运商", tracking_number="TEST-001"
            ),
            uuid4(),
        )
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
    request_id = str(uuid4())
    create_body = {"client_request_id": request_id, "reason": "PRIVATE_AFTERSALE_REASON"}
    create_path = f"/commerce/orders/{order.order_id}/aftersales"
    app = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="https://test",
            headers=headers,
        ) as client,
    ):
        assert (
            await client.post(create_path, json={**create_body, "amount_minor": 1})
        ).status_code == 422
        assert (
            await client.post(
                create_path, content=b"x" * 32769, headers={"Content-Type": "application/json"}
            )
        ).status_code == 413
        created = await client.post(create_path, json=create_body)
        assert created.status_code == 202, created.text
        original_create = created.json()
        created_detail = original_create["result"]
        assert all(
            datetime.fromisoformat(event["occurred_at"])
            <= datetime.fromisoformat(created_detail["case"]["updated_at"])
            for event in created_detail["events"]
        )
        case_id = original_create["case_id"]
        customer_path = f"/commerce/aftersales/{case_id}"
        merchant_path = f"/commerce/merchant/aftersales/{case_id}"

        async def oversized_chunks() -> AsyncIterator[bytes]:
            yield b"x" * 20000
            yield b"x" * 12769

        for action_path in (customer_path + "/actions", merchant_path + "/actions"):
            assert (
                await client.post(
                    action_path,
                    content=(oversized_chunks() if "merchant" in action_path else b"x" * 32769),
                    headers={"Content-Type": "application/json"},
                )
            ).status_code == 413
        current = (await client.get(customer_path)).json()["case"]
        assert current["status"] == "requested" and current["return_required"] is shipped
        assert not queried and not posted
        for list_path in ("/commerce/aftersales", "/commerce/merchant/aftersales"):
            listing = await client.get(list_path)
            assert listing.status_code == 200 and listing.headers["cache-control"] == "no-store"
            assert listing.json()["items"][0]["case_id"] == case_id
            assert "PRIVATE_AFTERSALE_REASON" not in listing.text
        assert (
            await client.get(
                customer_path,
                headers=harness.headers(
                    tenant_id=MANAGER.tenant_id,
                    customer_id=MANAGER.customer_id,
                    subject="wrong-subject",
                ),
            )
        ).status_code in {403, 404}
        approve: dict[str, object] = {
            "client_request_id": str(uuid4()),
            "action": "approve",
            "expected_version": current["version"],
            "note": "PRIVATE_APPROVAL_NOTE",
        }
        if shipped:
            approve["return_instructions"] = "PRIVATE_RETURN_ADDRESS"
        approved = await client.post(merchant_path + "/actions", json=approve)
        assert approved.status_code in {200, 202}, approved.text
        approve_receipt = approved.json()
        approved_detail = approve_receipt["result"]
        assert all(
            datetime.fromisoformat(event["occurred_at"])
            <= datetime.fromisoformat(approved_detail["case"]["updated_at"])
            for event in approved_detail["events"]
        )
        if shipped:
            current = (await client.get(customer_path)).json()["case"]
            assert current["status"] == "return_required" and not posted
            sent = await client.post(
                customer_path + "/actions",
                json={
                    "client_request_id": str(uuid4()),
                    "expected_version": current["version"],
                    "action": "ship_return",
                    "carrier": "合成退货承运商",
                    "tracking_no": "RETURN-001",
                },
            )
            assert sent.status_code in {200, 202}, sent.text
            current = (await client.get(merchant_path)).json()["case"]
            assert current["status"] == "return_in_transit" and not posted
            accepted = await client.post(
                merchant_path + "/actions",
                json={
                    "client_request_id": str(uuid4()),
                    "expected_version": current["version"],
                    "action": "accept_return",
                    "note": "PRIVATE_ACCEPT_NOTE",
                    "restock": restock,
                },
            )
            assert accepted.status_code in {200, 202}, accepted.text
        async with asyncio.timeout(20):
            while True:
                detail = await client.get(customer_path)
                assert detail.status_code == 200, detail.text
                latest = detail.json()
                assert all(
                    datetime.fromisoformat(event["occurred_at"])
                    <= datetime.fromisoformat(latest["case"]["updated_at"])
                    for event in latest["events"]
                )
                if latest["case"]["status"] == "refunded" or (
                    lost_response
                    and posted
                    and latest["case"]["failure_code"] == "REFUND_UNAVAILABLE"
                ):
                    break
                await asyncio.sleep(0.05)
        if lost_response:
            assert latest["case"]["status"] != "refunded"
            assert latest["case"]["order_status"] == "refund_pending"
        else:
            assert latest["case"]["refund_state"] == "succeeded"
            assert latest["case"]["order_status"] == "refunded"
        assert latest["case"]["restocked"] is restock
        assert "PRIVATE_REFUND_ACCOUNT" not in detail.text
        assert (await client.get(f"/commerce/orders/{order.order_id}")).json()["status"] == (
            "refund_pending" if lost_response else "refunded"
        )
        original_payment = (await client.get(f"/commerce/orders/{order.order_id}/payment")).json()
        assert original_payment["state"] == "paid"  # Immutable collection fact.
    after = await purchases.inventory(scope(MANAGER), product_id)
    assert after.on_hand == before.on_hand + (2 if restock else 0)
    assert after.reserved == before.reserved == 0
    if lost_response:
        from ecommerce_agent.infrastructure.database.aftersales_models import RefundRow

        # Advance only the persisted retry schedule after the original app has closed.
        # Keep the original refund ID, submitted marker and all channel parameters.
        async with factory.begin() as session:
            await session.execute(
                update(RefundRow)
                .where(
                    RefundRow.tenant_id == MANAGER.tenant_id,
                    RefundRow.order_id == order.order_id,
                )
                .values(next_attempt_at=datetime.now(UTC))
            )
    restarted = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="https://test",
            headers=headers,
        ) as client,
    ):
        assert (await client.post(create_path, json=create_body)).json() == original_create
        assert (
            await client.post(merchant_path + "/actions", json=approve)
        ).json() == approve_receipt
        assert (
            await client.get("/commerce/aftersales/requests/" + request_id)
        ).json() == original_create
        if lost_response:
            async with asyncio.timeout(20):
                while True:
                    latest = (await client.get(customer_path)).json()
                    if latest["case"]["status"] == "refunded":
                        break
                    await asyncio.sleep(0.05)
            assert latest["case"]["refund_state"] == "succeeded"
        else:
            assert (await client.get(customer_path)).json() == latest
    assert len(queried) == (2 if lost_response else 1)
    assert len(posted) == 1
    assert await purchases.inventory(scope(MANAGER), product_id) == after
    assert not harness.model_inputs
    for private in (
        "PRIVATE_AFTERSALE_REASON",
        "PRIVATE_APPROVAL_NOTE",
        "PRIVATE_RETURN_ADDRESS",
        "PRIVATE_ACCEPT_NOTE",
        "PRIVATE_REFUND_ACCOUNT",
        "PRIVATE_UNKNOWN_REFUND_RESPONSE",
        address().phone,
        address().address_line,
    ):
        assert private not in production_logs.getvalue()
