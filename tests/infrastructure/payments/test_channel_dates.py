from dataclasses import replace
from datetime import datetime

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from ecommerce_agent.commerce.aftersales import RefundCommand, RefundError
from ecommerce_agent.commerce.payments import PaymentCommand, PaymentError
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayOptions, WechatPayProvider
from ecommerce_agent.infrastructure.payments.wechatpay_refunds import WechatRefundProvider
from tests.infrastructure.payments.test_wechatpay import (
    command,
    keys,
    options,
    response,
    transaction,
)
from tests.infrastructure.payments.test_wechatpay_refunds import refund

__all__ = ["command", "keys", "options"]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["2026-09-12T00:01:02+08:00", "2026-09-11T16:01:02Z", None])
async def test_verified_payment_date_preserves_channel_instant(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    command: PaymentCommand,
    value: str | None,
) -> None:
    body = transaction(command)
    if value is not None:
        body["success_time"] = value
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response(keys[1], body))
    ) as client:
        result = await WechatPayProvider(client, options).query(command)
    assert result.paid_at == (datetime.fromisoformat(value) if value else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        None,
        123,
        "",
        "2026-09-12",
        "2026-09-12T01:00:00",
        "2026-09-12 01:00:00+08:00",
        "2026-02-30T00:00:00Z",
        "2026-09-12T00:00:00-00:00",
    ],
)
@pytest.mark.parametrize("kind", ["payment", "refund"])
async def test_present_invalid_channel_date_is_rejected(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    command: PaymentCommand,
    value: object,
    kind: str,
) -> None:
    refund_command = RefundCommand(
        command.payment_id, command.payment_id, "42000000001234567890", 1234, 1234, "CNY"
    )
    body = transaction(command) if kind == "payment" else refund(refund_command)
    body["success_time" if kind == "payment" else "create_time"] = value
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response(keys[1], body))
    ) as client:
        payment = WechatPayProvider(client, options)
        with pytest.raises(PaymentError if kind == "payment" else RefundError) as caught:
            if kind == "payment":
                await payment.query(command)
            else:
                await WechatRefundProvider(payment).query(refund_command)
    assert isinstance(caught.value, (PaymentError, RefundError))
    assert caught.value.code.endswith("VERIFICATION_FAILED")


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["submit", "query"])
@pytest.mark.parametrize("value", ["2026-09-12T00:01:02+08:00", None])
async def test_refund_uses_acceptance_not_success_time(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    command: PaymentCommand,
    operation: str,
    value: str | None,
) -> None:
    refund_command = RefundCommand(
        command.payment_id, command.payment_id, "42000000001234567890", 1234, 1234, "CNY"
    )
    body = refund(refund_command)
    body["success_time"] = "2026-09-13T18:00:00+08:00"
    if value is not None:
        body["create_time"] = value
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response(keys[1], body))
    ) as client:
        provider = WechatRefundProvider(WechatPayProvider(client, options))
        result = await getattr(provider, operation)(refund_command)
    assert result.accepted_at == (datetime.fromisoformat(value) if value else None)


def test_account_identity_survives_body_rotation_without_exposing_merchant(
    options: WechatPayOptions,
) -> None:
    client = httpx.AsyncClient()
    provider = WechatPayProvider(client, options)
    changed = WechatPayProvider(
        client,
        replace(options, appid="wxchanged", notify_url="https://shop.example.com/new-notify"),
    )
    other = WechatPayProvider(client, replace(options, mchid="1900000110"))
    assert provider.account_key == changed.account_key
    assert provider.key != changed.key
    assert provider.account_key != other.account_key
    assert options.mchid not in provider.account_key
    assert len(provider.account_key) <= 100
