from typing import Any
from uuid import uuid4

import pytest

from ecommerce_agent.core.settings import Settings


def payment_settings(**changes: object) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "wechatpay_mchid": "1900000109",
        "wechatpay_appid": "wx123",
        "wechatpay_merchant_serial": "ABC123",
        "wechatpay_private_key_pem": "private",
        "wechatpay_api_v3_key": "a" * 32,
        "wechatpay_public_key_id": "PUB_KEY_ID_123",
        "wechatpay_public_key_pem": "public",
        "wechatpay_notify_url": "https://shop.example/pay",
    }
    values.update(changes)
    return Settings(**values)


def test_payment_configuration_disabled_or_complete_only() -> None:
    from ecommerce_agent.infrastructure.payments.configuration import payment_options

    runtime_options: dict[str, Any] = {"_env_file": None}
    assert payment_options(Settings(**runtime_options)) is None
    with pytest.raises(ValueError, match="Payment configuration is invalid"):
        payment_options(Settings(**runtime_options, wechatpay_mchid="1234567890"))


def test_bill_account_binding_requires_complete_payment_configuration() -> None:
    from ecommerce_agent.infrastructure.payments.configuration import payment_options

    tenant = uuid4()
    incomplete: dict[str, Any] = {"_env_file": None, "wechatpay_bill_tenant_id": tenant}
    with pytest.raises(ValueError, match="Payment configuration is invalid"):
        payment_options(Settings(**incomplete))
    assert payment_options(payment_settings(wechatpay_bill_tenant_id=tenant)) is not None


def test_refund_notification_configuration_is_optional_and_preserves_payment_options() -> None:
    from ecommerce_agent.infrastructure.payments.configuration import payment_options

    original = payment_settings()
    configured = payment_settings(wechatpay_refund_notify_url="https://shop.example/refund")
    assert original.wechatpay_refund_notify_url is None
    assert configured.wechatpay_refund_notify_url == "https://shop.example/refund"
    assert payment_options(original) == payment_options(configured)


def test_refund_notification_configuration_requires_complete_payment_configuration() -> None:
    from ecommerce_agent.infrastructure.payments.configuration import payment_options

    runtime_options: dict[str, Any] = {"_env_file": None}
    with pytest.raises(ValueError, match="Payment configuration is invalid"):
        payment_options(
            Settings(**runtime_options, wechatpay_refund_notify_url="https://shop.example/refund")
        )


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://shop.example/refund",
        "//shop.example/refund",
        "/refund",
        "https:///refund",
        "https://user@shop.example/refund",
        "https://@shop.example/refund",
        "https://:pass@shop.example/refund",
        "https://shop.example/refund?x=1",
        "https://shop.example/refund?",
        "https://shop.example/refund#fragment",
        "https://shop.example/refund#",
        "https://shop.example/refund\n",
        " https://shop.example/refund",
        "https://shop.example/\trefund",
        "https://shop.example/\x7frefund",
        "https://shop.example/\u200brefund",
        "https://shop.example:bad/refund",
        "https://shop.example:65536/refund",
        "https://[malformed/refund",
        "https://shop.example\\other/refund",
    ],
)
def test_refund_notification_configuration_rejects_unsafe_urls(url: str) -> None:
    with pytest.raises(ValueError):
        payment_settings(wechatpay_refund_notify_url=url)


@pytest.mark.parametrize("length", [256, 257])
def test_refund_notification_configuration_enforces_channel_url_length(length: int) -> None:
    prefix = "https://shop.example/refund/"
    url = prefix + "x" * (length - len(prefix))
    if length == 257:
        with pytest.raises(ValueError, match="Refund notification URL is invalid"):
            payment_settings(wechatpay_refund_notify_url=url)
    else:
        assert payment_settings(wechatpay_refund_notify_url=url).wechatpay_refund_notify_url == url
