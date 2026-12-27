import base64
import hashlib
import json
import re
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from ecommerce_agent.commerce.payments import PaymentCommand, PaymentError
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayOptions, WechatPayProvider


@pytest.fixture(scope="module")
def keys() -> tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey]:
    return (rsa.generate_private_key(public_exponent=65537, key_size=2048),
            rsa.generate_private_key(public_exponent=65537, key_size=2048))


@pytest.fixture
def options(keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey]) -> WechatPayOptions:
    return WechatPayOptions(
        mchid="1900000109", appid="wx1234567890abcdef", merchant_serial="ABCDEF1234",
        private_key_pem=SecretStr(keys[0].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()).decode()),
        api_v3_key=SecretStr("a" * 32), platform_public_key_id="PUB_KEY_ID_0123456789",
        public_key_pem=keys[1].public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
        notify_url="https://shop.example.com/api/payments/wechatpay/notify",
    )


@pytest.fixture
def command() -> PaymentCommand:
    return PaymentCommand(UUID("01234567-89ab-cdef-0123-456789abcdef"), 1234, "CNY",
                          "商城订单", datetime.now(UTC) + timedelta(minutes=20))


def signed(
    key: rsa.RSAPrivateKey, raw: bytes, *, stamp: int | None = None,
) -> list[tuple[str, str]]:
    timestamp = str(int(time.time()) if stamp is None else stamp)
    nonce = "response-nonce"
    signature = key.sign(timestamp.encode() + b"\n" + nonce.encode() + b"\n" + raw + b"\n",
                         padding.PKCS1v15(), hashes.SHA256())
    return [("Wechatpay-Timestamp", timestamp), ("Wechatpay-Nonce", nonce),
            ("Wechatpay-Serial", "PUB_KEY_ID_0123456789"),
            ("Wechatpay-Signature", base64.b64encode(signature).decode())]


def response(key: rsa.RSAPrivateKey, body: object, status: int = 200) -> httpx.Response:
    raw = b"" if body is None else json.dumps(body).encode()
    return httpx.Response(status, content=raw, headers=signed(key, raw))


def transaction(command: PaymentCommand, state: str = "SUCCESS") -> dict[str, Any]:
    return {"appid": "wx1234567890abcdef", "mchid": "1900000109",
            "out_trade_no": command.trade_no, "trade_state": state, "trade_type": "NATIVE",
            "transaction_id": "42000000001234567890", "amount": {"total": 1234, "currency": "CNY"}}


def test_provider_identity_binds_original_body_config_but_allows_key_rotation(
    options: WechatPayOptions,
) -> None:
    client = httpx.AsyncClient()
    original = WechatPayProvider(client, options).key
    assert original != WechatPayProvider(client, replace(
        options, notify_url="https://shop.example.com/changed-notify")).key
    assert original != WechatPayProvider(client, replace(options, mchid="1900000110")).key
    assert original != WechatPayProvider(client, replace(options, appid="wxchanged")).key
    assert original == WechatPayProvider(client, replace(
        options, merchant_serial="ABCD", api_v3_key=SecretStr("b" * 32))).key
    assert len(original) <= 100


@pytest.mark.asyncio
async def test_native_create_signs_exact_body_and_fixed_expiry(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.mch.weixin.qq.com/v3/pay/transactions/native"
        auth = request.headers["authorization"]
        assert auth.startswith("WECHATPAY2-SHA256-RSA2048 ")
        fields = dict(re.findall(r'(\w+)="([^"]+)"', auth))
        assert fields["mchid"] == options.mchid
        assert fields["serial_no"] == options.merchant_serial
        canonical = (f'POST\n{request.url.raw_path.decode()}\n{fields["timestamp"]}\n'
                     f'{fields["nonce_str"]}\n').encode() + request.content + b"\n"
        keys[0].public_key().verify(base64.b64decode(fields["signature"]), canonical,
                                    padding.PKCS1v15(), hashes.SHA256())
        body = json.loads(request.content)
        assert body["out_trade_no"] == command.payment_id.hex
        assert body["amount"] == {"total": 1234, "currency": "CNY"}
        assert datetime.fromisoformat(body["time_expire"]) == command.expires_at
        assert body["notify_url"] == options.notify_url
        assert body["description"] == command.description
        return response(keys[1], {"code_url": "weixin://wxpay/bizpayurl/up?pr=test"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = WechatPayProvider(client, options)
        result = await provider.create(command)
        assert result.state == "open"
        assert result.amount_minor == 1234
        assert result.code_url == "weixin://wxpay/bizpayurl/up?pr=test"
        assert provider.key.startswith("wechatpay:")


@pytest.mark.asyncio
@pytest.mark.parametrize("remote,local", [
    ("NOTPAY", "open"), ("USERPAYING", "processing"), ("SUCCESS", "paid"),
    ("CLOSED", "closed"), ("REVOKED", "closed"), ("REFUND", "review"), ("PAYERROR", "review"),
])
async def test_query_state_mapping(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, remote: str, local: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.params["mchid"] == options.mchid
        assert request.url.path.endswith(command.trade_no)
        return response(keys[1], transaction(command, remote))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert (await WechatPayProvider(client, options).query(command)).state == local


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["signature", "serial", "duplicate", "old", "future", "size",
                                    "malformed", "unsigned_error", "redirect"])
async def test_untrusted_responses_fail_closed(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, failure: str,
) -> None:
    raw = json.dumps(transaction(command)).encode()
    if failure == "size":
        raw = b" " * (256 * 1024 + 1)
    if failure == "malformed":
        raw = b'{"broken"'
    stamp = int(time.time()) + {"old": -301, "future": 301}.get(failure, 0)
    headers = signed(keys[1], raw, stamp=stamp)
    if failure == "signature":
        raw += b" "
    if failure == "serial":
        headers[2] = ("Wechatpay-Serial", "wrong")
    if failure == "duplicate":
        headers.append(headers[0])
    if failure == "unsigned_error":
        raw, headers = b'{"code":"ORDER_NOT_EXIST"}', []
    status = 404 if failure == "unsigned_error" else 302 if failure == "redirect" else 200
    calls = 0
    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, content=raw, headers=[*headers, ("Location", "https://evil.test")])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True,
    ) as client:
        with pytest.raises(PaymentError) as exc:
            await WechatPayProvider(client, options).query(command)
        assert exc.value.code in {"PAYMENT_VERIFICATION_FAILED", "PAYMENT_UNAVAILABLE"}
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("appid", "other"), ("mchid", "other"), ("out_trade_no", "other"),
    ("amount", {"total": 12, "currency": "CNY"}),
    ("amount", {"total": 1234, "currency": "USD"}),
    ("amount", {"total": True, "currency": "CNY"}), ("transaction_id", ""),
])
async def test_query_rejects_mismatched_payment(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, field: str, value: object,
) -> None:
    body = transaction(command)
    body[field] = value
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: response(keys[1], body),
    )) as client:
        with pytest.raises(PaymentError, match="Payment operation") as exc:
            await WechatPayProvider(client, options).query(command)
        assert exc.value.code == "PAYMENT_VERIFICATION_FAILED"


@pytest.mark.asyncio
@pytest.mark.parametrize("close_code", [None, "ORDERPAID", "ORDERCLOSED", "ORDER_NOT_EXIST"])
async def test_close_always_queries_final_status(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, close_code: str | None,
) -> None:
    methods: list[str] = []
    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "POST":
            assert request.url.path.endswith("/close")
            assert json.loads(request.content) == {"mchid": options.mchid}
            return response(keys[1], None, 204) if close_code is None else response(
                keys[1], {"code": close_code}, 400)
        return response(keys[1], transaction(command))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert (await WechatPayProvider(client, options).close(command)).state == "paid"
    assert methods == ["POST", "GET"]


@pytest.mark.asyncio
async def test_missing_order_and_network_failure(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand,
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: response(keys[1], {"code": "ORDER_NOT_EXIST"}, 404),
    )) as client:
        assert (await WechatPayProvider(client, options).query(command)).state == "missing"
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("SECRET PROVIDER URL", request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(PaymentError) as exc:
            await WechatPayProvider(client, options).query(command)
        assert exc.value.code == "PAYMENT_UNAVAILABLE"
        assert "SECRET" not in str(exc.value)
        assert exc.value.__suppress_context__


def notification_body(options: WechatPayOptions, content: object) -> bytes:
    nonce = b"123456789012"
    aad = b"transaction"
    ciphertext = AESGCM(options.api_v3_key.get_secret_value().encode()).encrypt(
        nonce, json.dumps(content).encode(), aad)
    return json.dumps({"id": "event-123", "event_type": "TRANSACTION.SUCCESS",
                       "resource_type": "encrypt-resource", "resource": {
                           "algorithm": "AEAD_AES_256_GCM", "original_type": "transaction",
                           "nonce": nonce.decode(), "associated_data": aad.decode(),
                           "ciphertext": base64.b64encode(ciphertext).decode()}}).encode()


def test_verified_notification_returns_minimal_fields(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand,
) -> None:
    body = transaction(command)
    body["payer"] = {"openid": "PRIVATE-OPENID"}
    raw = notification_body(options, body)
    provider = WechatPayProvider(httpx.AsyncClient(), options)
    result = provider.notification(raw, signed(keys[1], raw))
    assert result.event_id == "event-123"
    assert result.trade_no == command.trade_no
    assert result.amount_minor == 1234
    assert result.digest == hashlib.sha256(raw).hexdigest()
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize("failure", ["tamper", "aes", "event", "merchant", "trade_no", "currency",
                                    "state", "amount", "algorithm", "duplicate_json"])
def test_notifications_reject_forgery_and_malformed_fields(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, failure: str,
) -> None:
    content = transaction(command)
    if failure == "merchant":
        content["mchid"] = "other"
    if failure == "trade_no":
        content["out_trade_no"] = "not-a-payment-id"
    if failure == "currency":
        content["amount"]["currency"] = "USD"
    if failure == "state":
        content["trade_state"] = "NOTPAY"
    if failure == "amount":
        content["amount"]["total"] = -1
    raw = notification_body(options, content)
    envelope = json.loads(raw)
    if failure == "event":
        envelope["event_type"] = "REFUND.SUCCESS"
    if failure == "algorithm":
        envelope["resource"]["algorithm"] = "WRONG"
    if failure == "aes":
        envelope["resource"]["ciphertext"] = base64.b64encode(b"x" * 50).decode()
    raw = json.dumps(envelope).encode()
    if failure == "duplicate_json":
        raw = raw[:-1] + b',"id":"duplicate"}'
    headers = signed(keys[1], raw)
    if failure == "tamper":
        raw += b" "
    provider = WechatPayProvider(httpx.AsyncClient(), options)
    with pytest.raises(PaymentError) as exc:
        provider.notification(raw, headers)
    assert exc.value.code == "PAYMENT_VERIFICATION_FAILED"


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://evil.test", "weixin://evil/bizpayurl?pr=a",
                                 "weixin://wxpay/bizpayurl", "weixin://wxpay/bizpayurl?pr=a#x",
                                 "weixin://[malformed/bizpayurl?pr=x"])
async def test_rejects_non_payment_code_url(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, url: str,
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: response(keys[1], {"code_url": url}),
    )) as client:
        with pytest.raises(PaymentError):
            await WechatPayProvider(client, options).create(command)


def test_options_validate_keys_and_hide_secrets(options: WechatPayOptions) -> None:
    assert options.api_v3_key.get_secret_value() not in repr(options)
    assert "BEGIN PRIVATE KEY" not in repr(options)
    with pytest.raises(PaymentError):
        WechatPayProvider(httpx.AsyncClient(), replace(options, api_v3_key=SecretStr("short")))


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [[], {}, None, 123, "SYSTEMERROR"])
async def test_unknown_close_errors_are_finite_and_do_not_claim_closed(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, code: object,
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: response(keys[1], {"code": code, "message": "PRIVATE"}, 400),
    )) as client:
        with pytest.raises(PaymentError) as exc:
            await WechatPayProvider(client, options).close(command)
        assert exc.value.code == "PAYMENT_UNAVAILABLE"
        assert "PRIVATE" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("amount,currency", [(0, "CNY"), (-1, "CNY"), (1234, "USD"),
                                           (True, "CNY"), (2**31, "CNY")])
async def test_unsupported_amount_never_contacts_channel(
    options: WechatPayOptions, command: PaymentCommand, amount: int, currency: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Unsupported amount must not reach the channel")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(PaymentError) as exc:
            await WechatPayProvider(client, options).create(
                replace(command, amount_minor=amount, currency=currency))
        assert exc.value.code == "PAYMENT_AMOUNT_UNSUPPORTED"


@pytest.mark.parametrize("header,value", [
    ("Wechatpay-Timestamp", "not-time"), ("Wechatpay-Timestamp", "01"),
    ("Wechatpay-Nonce", "line\nbreak"), ("Wechatpay-Signature", "WECHATPAY/SIGNTEST/test"),
    ("Wechatpay-Signature-Type", "unsupported"),
])
def test_notification_rejects_invalid_signature_headers(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: PaymentCommand, header: str, value: str,
) -> None:
    raw = notification_body(options, transaction(command))
    headers = [(name, item) for name, item in signed(keys[1], raw) if name != header]
    headers.append((header, value))
    with pytest.raises(PaymentError) as exc:
        WechatPayProvider(httpx.AsyncClient(), options).notification(raw, headers)
    assert exc.value.code == "PAYMENT_VERIFICATION_FAILED"
