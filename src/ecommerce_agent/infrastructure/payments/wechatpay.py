"""Wechat Pay API v3 Native, using pinned platform public-key verification.

All channel data is authenticated before interpretation. The application owns durable
notification deduplication and comparison with its stored payment amount.
"""

import base64
import binascii
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature, InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from ecommerce_agent.commerce.payments import (
    PaymentCommand,
    PaymentError,
    PaymentNotification,
    ProviderSnapshot,
)

_ORIGIN = "https://api.mch.weixin.qq.com"
_LIMIT = 256 * 1024
_SIGNATURE_TYPE = "WECHATPAY2-SHA256-RSA2048"


@dataclass(frozen=True, slots=True)
class WechatPayOptions:
    mchid: str
    appid: str
    merchant_serial: str
    private_key_pem: SecretStr = field(repr=False)
    api_v3_key: SecretStr = field(repr=False)
    platform_public_key_id: str
    public_key_pem: str = field(repr=False)
    notify_url: str


def _invalid() -> PaymentError:
    return PaymentError("PAYMENT_VERIFICATION_FAILED")


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid()
    return cast(dict[str, Any], value)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise _invalid()
        value[key] = item
    return value


def _json(raw: bytes) -> dict[str, Any]:
    try:
        return _object(json.loads(raw, object_pairs_hook=_unique_object))
    except (ValueError, UnicodeError, RecursionError):
        raise _invalid() from None


def _text(value: object, maximum: int = 128) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= maximum
            or any(ord(char) < 33 or ord(char) > 126 for char in value)):
        raise _invalid()
    return value


class WechatPayProvider:
    def __init__(self, client: httpx.AsyncClient, options: WechatPayOptions) -> None:
        self._client = client
        self._options = options
        try:
            if not re.fullmatch(r"[0-9]{6,32}", options.mchid):
                raise ValueError
            if not re.fullmatch(r"[A-Za-z0-9]{1,32}", options.appid):
                raise ValueError
            if not re.fullmatch(r"[A-Fa-f0-9]{1,64}", options.merchant_serial):
                raise ValueError
            if not re.fullmatch(r"PUB_KEY_ID_[A-Za-z0-9]{1,64}", options.platform_public_key_id):
                raise ValueError
            notify = urlsplit(options.notify_url)
            if (notify.scheme != "https" or not notify.hostname or notify.username
                    or notify.password or notify.fragment or notify.query
                    or any(ord(char) < 33 or ord(char) > 126 for char in options.notify_url)):
                raise ValueError
            private_key = serialization.load_pem_private_key(
                options.private_key_pem.get_secret_value().encode(), password=None)
            public_key = serialization.load_pem_public_key(options.public_key_pem.encode())
            api_key = options.api_v3_key.get_secret_value().encode()
            if (not isinstance(private_key, rsa.RSAPrivateKey) or private_key.key_size != 2048
                    or not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size != 2048
                    or len(api_key) != 32):
                raise ValueError
        except (ValueError, TypeError, UnsupportedAlgorithm):
            raise PaymentError("PAYMENT_UNAVAILABLE") from None
        self._private_key = private_key
        self._public_key = public_key
        self._aes = AESGCM(api_key)

    @property
    def key(self) -> str:
        # Bind every configured Native body field, while permitting signing-key rotation.
        body_config = json.dumps([
            self._options.mchid, self._options.appid, self._options.notify_url,
        ], separators=(",", ":")).encode()
        return "wechatpay:" + hashlib.sha256(body_config).hexdigest()

    @property
    def account_key(self) -> str:
        return "wechatpay-account:" + hashlib.sha256(self._options.mchid.encode()).hexdigest()

    def _verify(self, raw: bytes, headers: list[tuple[str, str]]) -> None:
        if len(raw) > _LIMIT:
            raise _invalid()
        fields: dict[str, str] = {}
        for name, value in headers:
            normalized = name.lower()
            if normalized.startswith("wechatpay-"):
                if normalized in fields:
                    raise _invalid()
                fields[normalized] = value
        stamp = _text(fields.get("wechatpay-timestamp"), 16)
        nonce = _text(fields.get("wechatpay-nonce"), 128)
        serial = _text(fields.get("wechatpay-serial"))
        signature = _text(fields.get("wechatpay-signature"), 512)
        if (not stamp.isascii() or not stamp.isdigit() or stamp != str(int(stamp))
                or abs(int(time.time()) - int(stamp)) >= 300
                or serial != self._options.platform_public_key_id
                or fields.get("wechatpay-signature-type", _SIGNATURE_TYPE) != _SIGNATURE_TYPE):
            raise _invalid()
        try:
            decoded = base64.b64decode(signature, validate=True)
            if len(decoded) != 256:
                raise _invalid()
            message = stamp.encode() + b"\n" + nonce.encode() + b"\n" + raw + b"\n"
            self._public_key.verify(decoded, message, padding.PKCS1v15(), hashes.SHA256())
        except (InvalidSignature, ValueError, binascii.Error):
            raise _invalid() from None

    async def _request(
        self, method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        raw = b"" if body is None else json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        authorization = self._authorization(method, path, raw)
        try:
            async with self._client.stream(
                method, _ORIGIN + path, content=raw, follow_redirects=False,
                headers={"Authorization": authorization, "Content-Type": "application/json",
                         "Accept": "application/json", "Accept-Encoding": "identity",
                         "Wechatpay-Serial": self._options.platform_public_key_id},
            ) as response:
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise _invalid()
                raw_response = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(raw_response) + len(chunk) > _LIMIT:
                        raise _invalid()
                    raw_response.extend(chunk)
                content = bytes(raw_response)
                self._verify(content, list(response.headers.multi_items()))
                if 300 <= response.status_code < 400:
                    raise PaymentError("PAYMENT_UNAVAILABLE")
                parsed = {} if response.status_code == 204 and not content else _json(content)
                return response.status_code, parsed
        except httpx.HTTPError:
            raise PaymentError("PAYMENT_UNAVAILABLE") from None

    def _authorization(self, method: str, path: str, raw: bytes) -> str:
        timestamp, nonce = str(int(time.time())), secrets.token_hex(16)
        canonical = f"{method}\n{path}\n{timestamp}\n{nonce}\n".encode() + raw + b"\n"
        signature = base64.b64encode(self._private_key.sign(
            canonical, padding.PKCS1v15(), hashes.SHA256())).decode()
        return (
            f'{_SIGNATURE_TYPE} mchid="{self._options.mchid}",nonce_str="{nonce}",'
            f'timestamp="{timestamp}",serial_no="{self._options.merchant_serial}",'
            f'signature="{signature}"'
        )

    @property
    def bill_merchant_id(self) -> str:
        """The statement parser must check the configured ordinary merchant scope."""
        return self._options.mchid

    async def download_trade_bill(self, download_url: str, expected_sha1: str) -> bytes:
        """Bounded bill-only transport: unsigned bytes require a trusted metadata hash.

        The bill adapter obtains that hash from a verified API v3 JSON response.
        General payment/refund requests continue requiring response signatures.
        """
        from ecommerce_agent.commerce.trade_bills import BillError
        from ecommerce_agent.infrastructure.payments.wechatpay_bill_csv import MAX_BILL_BYTES
        from ecommerce_agent.infrastructure.payments.wechatpay_bills import validated_download_path

        path = validated_download_path(download_url)
        if not re.fullmatch(r"[a-fA-F0-9]{40}", expected_sha1):
            raise BillError("BILL_VERIFICATION_FAILED")
        try:
            async with self._client.stream(
                "GET", download_url, follow_redirects=False,
                headers={"Authorization": self._authorization("GET", path, b""),
                         "Accept": "application/octet-stream", "Accept-Encoding": "identity",
                         "Wechatpay-Serial": self._options.platform_public_key_id},
            ) as response:
                if response.status_code != 200:
                    raise BillError("BILL_UNAVAILABLE")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise BillError("BILL_VERIFICATION_FAILED")
                length = response.headers.get("content-length")
                if length is not None and (not re.fullmatch(r"[0-9]{1,10}", length)
                                           or int(length) > MAX_BILL_BYTES):
                    raise BillError("BILL_TOO_LARGE")
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > MAX_BILL_BYTES:
                        raise BillError("BILL_TOO_LARGE")
                    raw.extend(chunk)
                if not secrets.compare_digest(hashlib.sha1(raw).hexdigest(), expected_sha1.lower()):
                    raise BillError("BILL_VERIFICATION_FAILED")
                return bytes(raw)
        except httpx.HTTPError:
            raise BillError("BILL_UNAVAILABLE") from None

    async def signed_request(
        self, method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Share authenticated API v3 transport with the original-payment refund adapter.

        Callers own endpoint semantics; responses and errors retain all existing
        signature, freshness, size and redirect protections before interpretation.
        """
        return await self._request(method, path, body)

    @staticmethod
    def _command(command: PaymentCommand) -> None:
        if (command.currency != "CNY" or type(command.amount_minor) is not int
                or not 1 <= command.amount_minor <= 2_147_483_647):
            raise PaymentError("PAYMENT_AMOUNT_UNSUPPORTED")

    @staticmethod
    def _channel_error() -> PaymentError:
        # Never include provider messages, request IDs, URLs or response bodies.
        return PaymentError("PAYMENT_UNAVAILABLE")

    async def create(self, command: PaymentCommand) -> ProviderSnapshot:
        self._command(command)
        if (command.expires_at.tzinfo is None or not command.description
                or len(command.description.encode()) > 127):
            raise PaymentError("PAYMENT_INVALID")
        status, body = await self._request("POST", "/v3/pay/transactions/native", {
            "appid": self._options.appid, "mchid": self._options.mchid,
            "description": command.description, "out_trade_no": command.trade_no,
            "notify_url": self._options.notify_url,
            "time_expire": command.expires_at.isoformat(),
            "amount": {"total": command.amount_minor, "currency": "CNY"},
        })
        if status != 200:
            if body.get("code") == "ORDERPAID":
                return await self.query(command)
            raise self._channel_error()
        code_url = _text(body.get("code_url"), 512)
        if not re.fullmatch(r"weixin://wxpay/bizpayurl(?:/up)?\?[^#\\\s]+", code_url):
            raise _invalid()
        return ProviderSnapshot("open", command.trade_no, command.amount_minor, "CNY",
                                code_url=code_url)

    def _transaction(self, body: dict[str, Any]) -> ProviderSnapshot:
        if body.get("appid") != self._options.appid or body.get("mchid") != self._options.mchid:
            raise _invalid()
        trade_no = _text(body.get("out_trade_no"), 32)
        if not re.fullmatch(r"[a-f0-9]{32}", trade_no):
            raise _invalid()
        amount = _object(body.get("amount"))
        total, currency = amount.get("total"), amount.get("currency")
        if type(total) is not int or not 1 <= total <= 2_147_483_647 or currency != "CNY":
            raise _invalid()
        if body.get("trade_type", "NATIVE") != "NATIVE":
            raise _invalid()
        remote_state = _text(body.get("trade_state"), 32)
        states: dict[str, Any] = {
            "NOTPAY": "open", "USERPAYING": "processing", "SUCCESS": "paid",
            "CLOSED": "closed", "REVOKED": "closed", "REFUND": "review", "PAYERROR": "review",
        }
        if remote_state not in states:
            raise _invalid()
        transaction_id = body.get("transaction_id")
        if remote_state == "SUCCESS":
            transaction_id = _text(transaction_id, 64)
        elif transaction_id is not None:
            transaction_id = _text(transaction_id, 64) if transaction_id else None
        from ecommerce_agent.infrastructure.payments.channel_time import channel_time

        try:
            paid_at = channel_time(body["success_time"]) if "success_time" in body else None
        except ValueError:
            raise _invalid() from None
        return ProviderSnapshot(
            states[remote_state], trade_no, total, "CNY", transaction_id, paid_at=paid_at,
        )

    async def query(self, command: PaymentCommand) -> ProviderSnapshot:
        self._command(command)
        status, body = await self._request(
            "GET", f"/v3/pay/transactions/out-trade-no/{command.trade_no}"
            f"?mchid={self._options.mchid}")
        if status != 200:
            if status in {400, 404} and body.get("code") == "ORDER_NOT_EXIST":
                return ProviderSnapshot("missing", command.trade_no)
            raise self._channel_error()
        snapshot = self._transaction(body)
        if (snapshot.trade_no != command.trade_no or snapshot.amount_minor != command.amount_minor
                or snapshot.currency != command.currency):
            raise _invalid()
        return snapshot

    async def close(self, command: PaymentCommand) -> ProviderSnapshot:
        self._command(command)
        status, body = await self._request(
            "POST", f"/v3/pay/transactions/out-trade-no/{command.trade_no}/close",
            {"mchid": self._options.mchid})
        if status != 204 and body.get("code") not in (
            "ORDERPAID", "ORDERCLOSED", "ORDER_NOT_EXIST",
        ):
            raise self._channel_error()
        # A close response does not establish the authoritative final payment state.
        return await self.query(command)

    def authenticated_notification(
        self, raw: bytes, headers: list[tuple[str, str]], *, original_type: str,
    ) -> tuple[str, str, dict[str, Any]]:
        """Verify and decrypt an API v3 callback before exposing merchant-bound facts.

        Both payment and refund adapters use the same signature, duplicate-field,
        freshness, resource and AES-GCM protections. Callers validate event semantics.
        """
        self._verify(raw, headers)
        envelope = _json(raw)
        if envelope.get("resource_type") != "encrypt-resource":
            raise _invalid()
        event_id = _text(envelope.get("id"), 128)
        event_type = _text(envelope.get("event_type"), 32)
        resource = _object(envelope.get("resource"))
        if (resource.get("algorithm") != "AEAD_AES_256_GCM"
                or resource.get("original_type") != original_type):
            raise _invalid()
        nonce = _text(resource.get("nonce"), 12).encode()
        aad = resource.get("associated_data", "")
        ciphertext = _text(resource.get("ciphertext"), _LIMIT)
        if len(nonce) != 12 or not isinstance(aad, str) or len(aad) > 128:
            raise _invalid()
        try:
            decrypted = self._aes.decrypt(
                nonce, base64.b64decode(ciphertext, validate=True), aad.encode())
        except (InvalidTag, ValueError, binascii.Error, UnicodeError):
            raise _invalid() from None
        body = _json(decrypted)
        if body.get("mchid") != self._options.mchid:
            raise _invalid()
        return event_id, event_type, body

    def notification(self, raw: bytes, headers: list[tuple[str, str]]) -> PaymentNotification:
        event_id, event_type, body = self.authenticated_notification(
            raw, headers, original_type="transaction")
        if event_type != "TRANSACTION.SUCCESS":
            raise _invalid()
        snapshot = self._transaction(body)
        if (snapshot.state != "paid" or snapshot.transaction_id is None
                or snapshot.amount_minor is None or snapshot.currency is None):
            raise _invalid()
        return PaymentNotification(event_id, snapshot.trade_no, snapshot.transaction_id,
                                   snapshot.amount_minor, snapshot.currency,
                                   hashlib.sha256(raw).hexdigest())
