"""Real refund adapter exercised through signed HTTP channel substitutes."""

import base64
import gzip
import hashlib
import json
import re
import time
from dataclasses import replace
from typing import Any
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from ecommerce_agent.commerce.aftersales import RefundCommand, RefundError
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayOptions, WechatPayProvider
from ecommerce_agent.infrastructure.payments.wechatpay_refunds import WechatRefundProvider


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
def command() -> RefundCommand:
    return RefundCommand(UUID("11234567-89ab-cdef-0123-456789abcdef"),
                         UUID("01234567-89ab-cdef-0123-456789abcdef"),
                         "42000000001234567890", 1234, 1234, "CNY")


def signed(key: rsa.RSAPrivateKey, raw: bytes, stamp: int | None = None) -> list[tuple[str, str]]:
    timestamp = str(int(time.time()) if stamp is None else stamp)
    nonce = "response-nonce"
    signature = key.sign(timestamp.encode() + b"\n" + nonce.encode() + b"\n" + raw + b"\n",
                         padding.PKCS1v15(), hashes.SHA256())
    return [("Wechatpay-Timestamp", timestamp), ("Wechatpay-Nonce", nonce),
            ("Wechatpay-Serial", "PUB_KEY_ID_0123456789"),
            ("Wechatpay-Signature", base64.b64encode(signature).decode())]


def response(key: rsa.RSAPrivateKey, body: object, status: int = 200) -> httpx.Response:
    raw = json.dumps(body).encode()
    return httpx.Response(status, content=raw, headers=signed(key, raw))


def refund(command: RefundCommand, status: str = "SUCCESS") -> dict[str, Any]:
    return {"out_refund_no": command.refund_no, "out_trade_no": command.trade_no,
            "transaction_id": command.transaction_id, "refund_id": "50000000382019052709732678859",
            "status": status, "channel": "ORIGINAL", "user_received_account": "PRIVATE-ACCOUNT",
            "amount": {"total": command.total_minor, "refund": command.refund_minor,
                       "currency": command.currency}}


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["submit", "query"])
async def test_refund_signs_exact_fixed_request_and_preserves_payment_identity(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, operation: str,
) -> None:
    captured: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = "/v3/refund/domestic/refunds"
        method = "POST" if operation == "submit" else "GET"
        if operation == "query":
            path += "/" + command.refund_no
        assert str(request.url) == "https://api.mch.weixin.qq.com" + path
        assert request.method == method
        assert request.headers["accept-encoding"] == "identity"
        assert request.headers["wechatpay-serial"] == options.platform_public_key_id
        auth = request.headers["authorization"]
        assert auth.startswith("WECHATPAY2-SHA256-RSA2048 ")
        fields = dict(re.findall(r'(\w+)="([^"]+)"', auth))
        assert fields["mchid"] == options.mchid
        assert fields["serial_no"] == options.merchant_serial
        canonical = (f'{method}\n{path}\n{fields["timestamp"]}\n'
                     f'{fields["nonce_str"]}\n').encode() + request.content + b"\n"
        keys[0].public_key().verify(base64.b64decode(fields["signature"]), canonical,
                                    padding.PKCS1v15(), hashes.SHA256())
        if operation == "submit":
            assert json.loads(request.content) == {
                "transaction_id": command.transaction_id, "out_refund_no": command.refund_no,
                "reason": "订单售后退款",
                "amount": {"total": 1234, "refund": 1234, "currency": "CNY"},
            }
        else:
            assert request.content == b""
        captured.append(request.content)
        return response(keys[1], refund(command, "PROCESSING"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        payment = WechatPayProvider(client, options)
        provider = WechatRefundProvider(payment)
        assert provider.key == payment.key
        result = await getattr(provider, operation)(command)
        await getattr(provider, operation)(command)
    assert captured[0] == captured[1]
    assert result.state == "processing"
    assert result.refund_no == command.refund_no
    assert result.trade_no == command.trade_no
    assert result.transaction_id == command.transaction_id
    assert result.total_minor == result.refund_minor == 1234
    assert result.currency == "CNY"
    assert result.channel_refund_id == "50000000382019052709732678859"
    assert "PRIVATE" not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["submit", "query"])
@pytest.mark.parametrize("remote,state", [
    ("SUCCESS", "succeeded"), ("PROCESSING", "processing"),
    ("CLOSED", "closed"), ("ABNORMAL", "abnormal"),
])
async def test_all_authenticated_refund_states(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, operation: str, remote: str, state: str,
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: response(keys[1], refund(command, remote)),
    )) as client:
        result = await getattr(WechatRefundProvider(WechatPayProvider(client, options)),
                               operation)(command)
    assert result.state == state


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["submit", "query"])
@pytest.mark.parametrize("field,value", [
    ("out_refund_no", "a" * 32), ("out_refund_no", None),
    ("out_trade_no", "a" * 32), ("transaction_id", "different-transaction"),
    ("refund_id", ""), ("refund_id", "x" * 33), ("refund_id", "line\nbreak"),
    ("refund_id", None), ("refund_id", 123), ("status", "NEW_STATE"), ("status", []),
    ("amount", []), ("amount.total", True), ("amount.total", 1235),
    ("amount.total", "1234"), ("amount.refund", True), ("amount.refund", 1233),
    ("amount.refund", 1234.0), ("amount.currency", "USD"),
])
async def test_response_binding_rejects_wrong_or_malformed_fields(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, operation: str, field: str, value: object,
) -> None:
    body = refund(command)
    if field.startswith("amount."):
        body["amount"][field.split(".")[1]] = value
    else:
        body[field] = value
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: response(keys[1], body),
    )) as client:
        with pytest.raises(RefundError) as exc:
            await getattr(WechatRefundProvider(WechatPayProvider(client, options)),
                          operation)(command)
    assert exc.value.code == "REFUND_VERIFICATION_FAILED"
    assert "PRIVATE" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    "tamper", "wrong_key", "stale", "duplicate_header", "unknown_serial", "unsigned",
    "signature_type", "signature_test", "duplicate_json", "duplicate_amount", "too_large",
    "compression", "malformed_json", "json_array",
])
async def test_refund_reuses_fail_closed_authenticated_transport(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, failure: str,
) -> None:
    raw = json.dumps(refund(command)).encode()
    if failure == "duplicate_json":
        raw = raw[:-1] + b',"status":"SUCCESS"}'
    if failure == "duplicate_amount":
        raw = raw.replace(b'"total": 1234', b'"total": 1234,"total": 1234')
    if failure == "too_large":
        raw = b" " * (256 * 1024) + raw
    if failure == "malformed_json":
        raw = b"PRIVATE MALFORMED"
    if failure == "json_array":
        raw = b"[]"
    headers = signed(keys[0] if failure == "wrong_key" else keys[1], raw,
                     int(time.time()) - 310 if failure == "stale" else None)
    if failure == "tamper":
        raw += b" "
    if failure == "duplicate_header":
        headers.append(headers[0])
    if failure == "unknown_serial":
        headers = [(key, "PUB_KEY_ID_OTHER" if key == "Wechatpay-Serial" else value)
                   for key, value in headers]
    if failure == "unsigned":
        headers = []
    if failure == "signature_type":
        headers.append(("Wechatpay-Signature-Type", "wrong"))
    if failure == "signature_test":
        headers = [(key, "WECHATPAY/SIGNTEST/private" if key == "Wechatpay-Signature" else value)
                   for key, value in headers]
    if failure == "compression":
        raw = gzip.compress(raw)
        headers.append(("Content-Encoding", "gzip"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=raw, headers=headers),
    )) as client:
        with pytest.raises(RefundError) as exc:
            await WechatRefundProvider(WechatPayProvider(client, options)).query(command)
    assert exc.value.code == "REFUND_VERIFICATION_FAILED"
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__
    assert "PRIVATE" not in str(exc.value)


@pytest.mark.asyncio
async def test_only_signed_documented_not_found_allows_submission_recovery(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand,
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: response(keys[1], {"code": "RESOURCE_NOT_EXISTS"}, 404),
    )) as client:
        result = await WechatRefundProvider(WechatPayProvider(client, options)).query(command)
    assert result.state == "missing"
    assert result.refund_no == command.refund_no
    assert result.trade_no == command.trade_no
    assert result.channel_refund_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("operation,status,code", [
    ("submit", 404, "RESOURCE_NOT_EXISTS"), ("query", 400, "RESOURCE_NOT_EXISTS"),
    ("query", 500, "RESOURCE_NOT_EXISTS"), ("query", 404, "MCH_NOT_EXISTS"),
    ("query", 404, "REFUND_NOT_EXIST"), ("query", 404, []), ("query", 404, {}),
    ("query", 404, None), ("query", 401, "SIGN_ERROR"),
    ("submit", 400, "NOTENOUGH"), ("submit", 409, "RESOURCE_ALREADY_EXISTS"),
    ("submit", 201, "SUCCESS"), ("query", 204, "SUCCESS"), ("query", 302, "REDIRECT"),
])
async def test_other_http_errors_remain_finite_and_do_not_infer_missing_or_success(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, operation: str, status: int, code: object,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        result = response(keys[1], {"code": code, "message": "PRIVATE-CHANNEL"}, status)
        result.headers["location"] = "https://evil.example/PRIVATE"
        return result

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                 follow_redirects=True) as client:
        with pytest.raises(RefundError) as exc:
            await getattr(WechatRefundProvider(WechatPayProvider(client, options)),
                          operation)(command)
    assert exc.value.code == "REFUND_UNAVAILABLE"
    assert "PRIVATE" not in str(exc.value)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_unsigned_missing_is_verification_failure(
    options: WechatPayOptions, command: RefundCommand,
) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(404, json={"code": "RESOURCE_NOT_EXISTS"}),
    )) as client:
        with pytest.raises(RefundError) as exc:
            await WechatRefundProvider(WechatPayProvider(client, options)).query(command)
    assert exc.value.code == "REFUND_VERIFICATION_FAILED"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["submit", "query"])
async def test_transport_failure_is_redacted_refund_error(
    options: WechatPayOptions, command: RefundCommand, operation: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("PRIVATE-TRANSPORT", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RefundError) as exc:
            await getattr(WechatRefundProvider(WechatPayProvider(client, options)),
                          operation)(command)
    assert exc.value.code == "REFUND_UNAVAILABLE"
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__
    assert "PRIVATE" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["submit", "query"])
@pytest.mark.parametrize("changes", [
    {"refund_minor": 0}, {"refund_minor": True}, {"total_minor": True},
    {"refund_minor": 1235}, {"total_minor": 2**31}, {"refund_minor": -1},
    {"currency": "USD"}, {"transaction_id": ""}, {"transaction_id": "x" * 33},
    {"transaction_id": "PRIVATE\nINJECTION"}, {"refund_id": "not-uuid"},
    {"payment_id": "not-uuid"},
])
async def test_invalid_command_does_not_contact_channel(
    options: WechatPayOptions, command: RefundCommand, operation: str, changes: dict[str, Any],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid refund command must not reach channel")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RefundError) as exc:
            await getattr(WechatRefundProvider(WechatPayProvider(client, options)),
                          operation)(replace(command, **changes))
    assert exc.value.code == "REFUND_VERIFICATION_FAILED"


def refund_notification_body(
    options: WechatPayOptions, content: dict[str, Any], *, event: str = "REFUND.SUCCESS",
    plaintext: bytes | None = None,
) -> bytes:
    nonce = b"123456789012"
    ciphertext = AESGCM(options.api_v3_key.get_secret_value().encode()).encrypt(
        nonce, json.dumps(content).encode() if plaintext is None else plaintext, b"")
    return json.dumps({
        "id": "refund-event-123", "event_type": event, "resource_type": "encrypt-resource",
        "resource": {"algorithm": "AEAD_AES_256_GCM", "original_type": "refund",
                     "nonce": nonce.decode(), "ciphertext": base64.b64encode(ciphertext).decode()},
    }).encode()


def refund_notification(command: RefundCommand, status: str = "SUCCESS") -> dict[str, Any]:
    content = refund(command, status)
    content["mchid"] = "1900000109"
    content["refund_status"] = content.pop("status")
    del content["amount"]["currency"]
    return content


@pytest.mark.parametrize("remote,state", [
    ("SUCCESS", "succeeded"), ("CLOSED", "closed"), ("ABNORMAL", "abnormal"),
])
@pytest.mark.parametrize("currency", [None, "CNY"])
def test_refund_notification_authenticates_and_returns_only_selected_facts(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, remote: str, state: str, currency: str | None,
) -> None:
    content = refund_notification(command, remote)
    if currency is not None:
        content["amount"]["currency"] = currency
    raw = refund_notification_body(options, content, event="REFUND." + remote)
    payment = WechatPayProvider(httpx.AsyncClient(), options)
    result = WechatRefundProvider(payment).notification(raw, signed(keys[1], raw))
    assert result.event_id == "refund-event-123"
    assert result.digest == hashlib.sha256(raw).hexdigest()
    assert result.state == state
    assert result.refund_no == command.refund_no
    assert result.trade_no == command.trade_no
    assert result.transaction_id == command.transaction_id
    assert result.channel_refund_id == content["refund_id"]
    assert result.total_minor == result.refund_minor == 1234
    assert result.currency == currency
    assert "PRIVATE" not in repr(result)
    assert not hasattr(result, "user_received_account")


@pytest.mark.parametrize("field,value", [
    ("mchid", "other"), ("out_refund_no", "INVALID"), ("out_trade_no", "INVALID"),
    ("out_refund_no", "A" * 32), ("out_trade_no", "a" * 33),
    ("transaction_id", ""), ("transaction_id", "x" * 33), ("transaction_id", "a\nb"),
    ("refund_id", ""), ("refund_id", "x" * 33), ("refund_id", []),
    ("refund_status", "CLOSED"), ("refund_status", "PROCESSING"), ("refund_status", []),
    ("amount", []), ("amount.total", True), ("amount.total", 0),
    ("amount.total", 2**31), ("amount.total", "1234"),
    ("amount.refund", 0), ("amount.refund", True), ("amount.refund", 1234.0),
    ("amount.refund", 1235), ("amount.currency", "USD"), ("amount.currency", None),
])
def test_refund_notification_rejects_invalid_channel_facts(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, field: str, value: object,
) -> None:
    content = refund_notification(command)
    if field.startswith("amount."):
        content["amount"][field.split(".")[1]] = value
    else:
        content[field] = value
    raw = refund_notification_body(options, content)
    with pytest.raises(RefundError) as exc:
        WechatRefundProvider(WechatPayProvider(httpx.AsyncClient(), options)).notification(
            raw, signed(keys[1], raw))
    assert exc.value.code == "REFUND_VERIFICATION_FAILED"
    assert "PRIVATE" not in str(exc.value)


@pytest.mark.parametrize("failure", [
    "tamper", "wrong_key", "stale", "duplicate_header", "unknown_serial", "unsigned",
    "signature_type", "signature_test", "duplicate_json", "duplicate_plaintext", "too_large",
    "malformed_json", "json_array", "event", "resource_type", "original_type", "algorithm",
    "aes", "nonce", "aad", "id", "event_object",
])
def test_refund_notification_reuses_fail_closed_authentication_and_decryption(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, failure: str,
) -> None:
    content = refund_notification(command)
    plaintext = None
    if failure == "duplicate_plaintext":
        plaintext = json.dumps(content).encode()[:-1] + b',"mchid":"1900000109"}'
    envelope = json.loads(refund_notification_body(options, content, plaintext=plaintext))
    if failure in {"event", "event_object"}:
        envelope["event_type"] = "TRANSACTION.SUCCESS" if failure == "event" else []
    if failure == "resource_type":
        envelope["resource_type"] = "plaintext"
    if failure in {"original_type", "algorithm", "nonce", "aad", "aes"}:
        field = {"aad": "associated_data", "aes": "ciphertext"}.get(failure, failure)
        envelope["resource"][field] = "wrong"
    if failure == "id":
        envelope["id"] = "private\ninvalid"
    raw = json.dumps(envelope).encode()
    if failure == "duplicate_json":
        raw = raw[:-1] + b',"id":"duplicate"}'
    if failure == "too_large":
        raw = b" " * (256 * 1024) + raw
    if failure == "malformed_json":
        raw = b"PRIVATE MALFORMED"
    if failure == "json_array":
        raw = b"[]"
    headers = signed(keys[0] if failure == "wrong_key" else keys[1], raw,
                     int(time.time()) - 310 if failure == "stale" else None)
    if failure == "tamper":
        raw += b" "
    if failure == "duplicate_header":
        headers.append((headers[0][0].lower(), headers[0][1]))
    if failure == "unknown_serial":
        headers = [(name, "PUB_KEY_ID_OTHER" if name == "Wechatpay-Serial" else value)
                   for name, value in headers]
    if failure == "unsigned":
        headers = []
    if failure == "signature_type":
        headers.append(("Wechatpay-Signature-Type", "wrong"))
    if failure == "signature_test":
        headers = [(name, "WECHATPAY/SIGNTEST/private" if name == "Wechatpay-Signature" else value)
                   for name, value in headers]
    with pytest.raises(RefundError) as exc:
        WechatRefundProvider(WechatPayProvider(httpx.AsyncClient(), options)).notification(
            raw, headers)
    assert exc.value.code == "REFUND_VERIFICATION_FAILED"
    assert exc.value.__cause__ is None
    assert "PRIVATE" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("notify_url", [None, "https://old.example/refund-notify"])
async def test_refund_submission_replays_command_url_despite_current_configuration(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, notify_url: str | None,
) -> None:
    captured: list[bytes] = []
    command = replace(command, notify_url=notify_url)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if notify_url is None:
            assert "notify_url" not in body
        else:
            assert body["notify_url"] == notify_url
        captured.append(request.content)
        return response(keys[1], refund(command))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        payment = WechatPayProvider(client, options)
        for url in (None, "https://new.example/refund-notify"):
            provider = WechatRefundProvider(payment, notification_url=url)
            assert provider.key == payment.key
            assert provider.notification_url == url
            await provider.submit(command)
    assert captured[0] == captured[1]


@pytest.mark.parametrize("url", [
    "http://shop.example/refund", "https://@shop.example/refund", "https://shop.example/refund?",
    "https://shop.example/refund#", "https://shop.example/refund\n", "https://shop.example:bad/",
    "https://shop.example\\bad/", "https://shop.example/" + "x" * 2048, 123,
])
def test_refund_provider_rejects_unsafe_configured_callback(
    options: WechatPayOptions, url: Any,
) -> None:
    with pytest.raises(RefundError) as exc:
        WechatRefundProvider(WechatPayProvider(httpx.AsyncClient(), options), notification_url=url)
    assert exc.value.code == "REFUND_UNAVAILABLE"
    assert exc.value.__cause__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://shop.example/refund", "https://user@shop.example/refund", "https://shop.example/?x=1",
    "https://shop.example/#", "https://shop.example/\n", "https://shop.example:bad/", 123,
])
async def test_invalid_original_callback_never_reaches_channel(
    options: WechatPayOptions, command: RefundCommand, url: Any,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid refund callback must not reach channel")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RefundError) as exc:
            await WechatRefundProvider(WechatPayProvider(client, options)).submit(
                replace(command, notify_url=url))
    assert exc.value.code == "REFUND_VERIFICATION_FAILED"


@pytest.mark.parametrize("length", [256, 257])
def test_refund_provider_enforces_channel_callback_url_length(
    options: WechatPayOptions, length: int,
) -> None:
    prefix = "https://shop.example/refund/"
    url = prefix + "x" * (length - len(prefix))
    payment = WechatPayProvider(httpx.AsyncClient(), options)
    if length == 257:
        with pytest.raises(RefundError) as exc:
            WechatRefundProvider(payment, notification_url=url)
        assert exc.value.code == "REFUND_UNAVAILABLE"
    else:
        assert WechatRefundProvider(payment, notification_url=url).notification_url == url


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [256, 257])
async def test_original_callback_length_is_checked_before_submission_without_truncation(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey], options: WechatPayOptions,
    command: RefundCommand, length: int,
) -> None:
    prefix = "https://original.example/refund/"
    url = prefix + "x" * (length - len(prefix))
    command = replace(command, notify_url=url)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        assert json.loads(request.content)["notify_url"] == url
        return response(keys[1], refund(command))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = WechatRefundProvider(WechatPayProvider(client, options))
        if length == 257:
            with pytest.raises(RefundError) as exc:
                await provider.submit(command)
            assert exc.value.code == "REFUND_VERIFICATION_FAILED"
            assert calls == []
        else:
            assert (await provider.submit(command)).state == "succeeded"
            assert calls == ["POST"]
    assert command.notify_url == url
