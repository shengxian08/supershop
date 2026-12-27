import base64
import hashlib
import re
from dataclasses import FrozenInstanceError
from datetime import date
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ecommerce_agent.commerce.trade_bills import BillError
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayOptions, WechatPayProvider
from tests.infrastructure.payments.test_wechatpay import keys, options, response
from tests.infrastructure.payments.test_wechatpay_bill_csv import DAY, statement

# Re-export fixtures for pytest discovery.
__all__ = ["keys", "options"]
URL = "https://api.mch.weixin.qq.com/v3/billdownload/file?token=abc%2Fde%2bf%3D"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v3/billdownload/file", "/v3/bill/downloadurl"])
async def test_download_signs_original_url_and_verifies_unsigned_body(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    path: str,
) -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bills import WechatTradeBillProvider

    raw = statement()
    url = URL.replace("/v3/billdownload/file", path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        auth = dict(re.findall(r'(\w+)="([^"]+)"', request.headers["authorization"]))
        canonical = (
            f"GET\n{request.url.raw_path.decode()}\n{auth['timestamp']}\n{auth['nonce_str']}\n\n"
        ).encode()
        keys[0].public_key().verify(
            base64.b64decode(auth["signature"]), canonical, padding.PKCS1v15(), hashes.SHA256()
        )
        assert request.headers["accept-encoding"] == "identity"
        if len(requests) == 1:
            assert request.url.raw_path == b"/v3/bill/tradebill?bill_date=2026-09-12&bill_type=ALL"
            return response(
                keys[1],
                {
                    "hash_type": "SHA1",
                    "hash_value": hashlib.sha1(raw).hexdigest(),
                    "download_url": url,
                },
            )
        assert str(request.url) == url
        return httpx.Response(200, content=raw)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        payment = WechatPayProvider(client, options)
        provider = WechatTradeBillProvider(payment)
        bill = await provider.download(DAY)
        assert provider.key == payment.key
        assert bill.entries[0].amount_minor == 1000
        assert bill.sha256 == hashlib.sha256(raw).hexdigest()
        assert bill.channel_sha1 == hashlib.sha1(raw).hexdigest()
        assert not bill.no_statement and len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        URL.replace("https:", "http:"),
        URL.replace("api.mch.weixin.qq.com", "evil.example"),
        URL.replace("api.mch.weixin.qq.com", "api.mch.weixin.qq.com.evil.example"),
        URL.replace("api.mch.weixin.qq.com", "user@api.mch.weixin.qq.com"),
        URL.replace("api.mch.weixin.qq.com", "api.mch.weixin.qq.com:443"),
        URL + "#fragment",
        URL + "&token=second",
        URL.split("?")[0] + "?token=",
        URL.replace("/v3/", "/v3/../v3/"),
        URL.replace("/v3/", "/%76%33/"),
        URL.replace("file?", "file\\?"),
        URL + "\n",
        URL + "汉",
        URL + "%GG",
        URL + "%",
        URL.split("?")[0] + "?%74oken=x",
        URL + "&other=1",
        URL + "%0A",
        URL + "%252f",
        URL.replace("token=", "token=%5c"),
        URL + "%26token%3Dx",
        URL + "%FF",
    ],
)
async def test_invalid_download_url_is_rejected_before_second_http_request(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    url: str,
) -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bills import WechatTradeBillProvider

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert calls == 1
        return response(keys[1], {"hash_type": "SHA1", "hash_value": "a" * 40, "download_url": url})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BillError, match="BILL_VERIFICATION_FAILED") as error:
            await WechatTradeBillProvider(WechatPayProvider(client, options)).download(DAY)
        assert "token" not in str(error.value)
        assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (400, "NO_STATEMENT_EXIST", None),
        (404, "NO_STATEMENT_EXIST", "BILL_UNAVAILABLE"),
        (400, "STATEMENT_CREATING", "BILL_NOT_READY"),
        (500, "SYSTEM_ERROR", "BILL_UNAVAILABLE"),
        (200, "NO_STATEMENT_EXIST", "BILL_VERIFICATION_FAILED"),
    ],
)
async def test_authenticated_channel_errors_have_fixed_semantics(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    status: int,
    code: str,
    expected: str | None,
) -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bills import WechatTradeBillProvider

    def handler(request: httpx.Request) -> httpx.Response:
        return response(keys[1], {"code": code, "message": "sensitive-channel-message"}, status)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = WechatTradeBillProvider(WechatPayProvider(client, options))
        if expected:
            with pytest.raises(BillError, match=expected):
                await provider.download(DAY)
        else:
            bill = await provider.download(DAY)
            assert bill.no_statement and bill.entries == () and bill.sha256 is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("bad_sha1", "BILL_VERIFICATION_FAILED"),
        ("missing_sha1", "BILL_VERIFICATION_FAILED"),
        ("bad_algorithm", "BILL_VERIFICATION_FAILED"),
        ("unsigned_json", "BILL_VERIFICATION_FAILED"),
        ("unsigned_no_statement", "BILL_VERIFICATION_FAILED"),
        ("oversize", "BILL_TOO_LARGE"),
        ("compressed", "BILL_VERIFICATION_FAILED"),
        ("redirect", "BILL_UNAVAILABLE"),
        ("download_error", "BILL_UNAVAILABLE"),
        ("network", "BILL_UNAVAILABLE"),
        ("bad_csv", "BILL_FORMAT_UNSUPPORTED"),
    ],
)
async def test_transport_integrity_and_bounds(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
    case: str,
    expected: str,
) -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bills import WechatTradeBillProvider

    raw = b"invalid csv" if case == "bad_csv" else statement()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            if case == "network":
                raise httpx.ConnectError("sensitive", request=request)
            if case == "unsigned_json":
                return httpx.Response(200, json={"download_url": URL})
            if case == "unsigned_no_statement":
                return httpx.Response(400, json={"code": "NO_STATEMENT_EXIST"})
            metadata: dict[str, Any] = {
                "hash_type": "SHA1",
                "hash_value": hashlib.sha1(raw).hexdigest(),
                "download_url": URL,
            }
            if case == "bad_sha1":
                metadata["hash_value"] = "a" * 40
            if case == "missing_sha1":
                del metadata["hash_value"]
            if case == "bad_algorithm":
                metadata["hash_type"] = "MD5"
            return response(keys[1], metadata)
        if case == "oversize":
            return httpx.Response(200, content=b"x" * (20 * 1024 * 1024 + 1))
        if case == "compressed":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"})
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://evil.example"})
        if case == "download_error":
            return httpx.Response(403, json={"message": "sensitive"})
        return httpx.Response(200, content=raw)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        with pytest.raises(BillError, match=expected):
            await WechatTradeBillProvider(WechatPayProvider(client, options)).download(DAY)
        assert calls <= 2


def test_trade_bill_contract_is_immutable() -> None:
    from ecommerce_agent.commerce.trade_bills import BillError, TradeBill

    bill = TradeBill(date(2026, 9, 12), (), None, None, no_statement=True)
    assert bill.no_statement
    assert str(BillError("BILL_UNAVAILABLE")) == "BILL_UNAVAILABLE"
    with pytest.raises(FrozenInstanceError):
        bill.no_statement = False  # type: ignore[misc]


@pytest.mark.parametrize("url", ["https://[?token=x", "https://api.mch.weixin.qq.com/[?token=x"])
def test_malformed_url_always_uses_safe_bill_error(url: str) -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bills import validated_download_path

    with pytest.raises(BillError, match="BILL_VERIFICATION_FAILED"):
        validated_download_path(url)


@pytest.mark.asyncio
async def test_bill_account_identity_tracks_original_merchant(
    options: WechatPayOptions,
) -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bills import WechatTradeBillProvider

    async with httpx.AsyncClient() as client:
        payment = WechatPayProvider(client, options)
        provider = WechatTradeBillProvider(payment)
        assert (
            provider.account_key
            == "wechatpay-account:" + hashlib.sha256(options.mchid.encode()).hexdigest()
        )


@pytest.mark.asyncio
async def test_stream_limit_is_enforced_without_content_length(
    keys: tuple[rsa.RSAPrivateKey, rsa.RSAPrivateKey],
    options: WechatPayOptions,
) -> None:
    from collections.abc import AsyncIterator

    from ecommerce_agent.infrastructure.payments.wechatpay_bills import WechatTradeBillProvider

    class ChunkedBill(httpx.AsyncByteStream):
        closed = False
        yielded = 0

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(6):
                self.yielded += 1
                yield b"x" * (5 * 1024 * 1024)

        async def aclose(self) -> None:
            self.closed = True

    stream = ChunkedBill()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return response(
                keys[1], {"hash_type": "SHA1", "hash_value": "a" * 40, "download_url": URL}
            )
        return httpx.Response(200, stream=stream)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BillError, match="BILL_TOO_LARGE"):
            await WechatTradeBillProvider(WechatPayProvider(client, options)).download(DAY)
    assert stream.closed and stream.yielded == 5
