"""An optional channel must be fully configured before accepting payment tasks."""

from ecommerce_agent.core.settings import Settings, validate_refund_notify_url
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayOptions


def payment_options(settings: Settings) -> WechatPayOptions | None:
    values = (
        settings.wechatpay_mchid,
        settings.wechatpay_appid,
        settings.wechatpay_merchant_serial,
        settings.wechatpay_private_key_pem,
        settings.wechatpay_api_v3_key,
        settings.wechatpay_public_key_id,
        settings.wechatpay_public_key_pem,
        settings.wechatpay_notify_url,
    )
    if (all(value is None for value in values) and settings.wechatpay_refund_notify_url is None
            and settings.wechatpay_bill_tenant_id is None):
        return None
    if any(value is None for value in values):
        raise ValueError("Payment configuration is invalid.")
    if settings.wechatpay_refund_notify_url is not None:
        validate_refund_notify_url(settings.wechatpay_refund_notify_url)
    assert settings.wechatpay_mchid is not None and settings.wechatpay_appid is not None
    assert settings.wechatpay_merchant_serial is not None
    assert (
        settings.wechatpay_private_key_pem is not None and settings.wechatpay_api_v3_key is not None
    )
    assert (
        settings.wechatpay_public_key_id is not None
        and settings.wechatpay_public_key_pem is not None
    )
    assert settings.wechatpay_notify_url is not None
    return WechatPayOptions(
        mchid=settings.wechatpay_mchid,
        appid=settings.wechatpay_appid,
        merchant_serial=settings.wechatpay_merchant_serial,
        private_key_pem=settings.wechatpay_private_key_pem,
        api_v3_key=settings.wechatpay_api_v3_key,
        platform_public_key_id=settings.wechatpay_public_key_id,
        public_key_pem=settings.wechatpay_public_key_pem.get_secret_value(),
        notify_url=settings.wechatpay_notify_url,
    )
