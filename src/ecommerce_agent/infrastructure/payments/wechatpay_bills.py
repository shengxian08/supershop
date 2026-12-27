"""Authenticated API v3 ALL statement download, separate from payment responses."""

import hashlib
import re
from datetime import date
from urllib.parse import unquote, urlsplit

import httpx

from ecommerce_agent.commerce.payments import PaymentError
from ecommerce_agent.commerce.trade_bills import BillError, TradeBill
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayProvider
from ecommerce_agent.infrastructure.payments.wechatpay_bill_csv import parse_trade_bill


def validated_download_path(value: object) -> str:
    """Permit only the original, unambiguous Wechat bill token URL; never normalize it."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 4096
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
        or "\\" in value
        or "#" in value
        or re.search(r"%(?![a-fA-F0-9]{2})", value)
    ):
        raise BillError("BILL_VERIFICATION_FAILED")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise BillError("BILL_VERIFICATION_FAILED") from None
    if (
        parts.scheme != "https"
        or parts.netloc != "api.mch.weixin.qq.com"
        or parts.path not in {"/v3/billdownload/file", "/v3/bill/downloadurl"}
        or not parts.query.startswith("token=")
        or "&" in parts.query
    ):
        raise BillError("BILL_VERIFICATION_FAILED")
    token = parts.query[6:]
    # Tokens may contain base64/url-safe base64 characters and their percent escapes.
    # A second decode, encoded delimiters, controls and alternate query names are invalid.
    decoded = unquote(token, encoding="ascii", errors="replace")
    if not decoded or not re.fullmatch(r"[A-Za-z0-9_+/=.-]+", decoded):
        raise BillError("BILL_VERIFICATION_FAILED")
    path = parts.path + "?" + parts.query
    if httpx.URL(value).raw_path != path.encode("ascii"):
        raise BillError("BILL_VERIFICATION_FAILED")
    return path


class WechatTradeBillProvider:
    def __init__(self, payment_provider: WechatPayProvider) -> None:
        self._payment_provider = payment_provider

    @property
    def key(self) -> str:
        return self._payment_provider.key

    @property
    def account_key(self) -> str:
        return self._payment_provider.account_key

    async def download(self, bill_date: date) -> TradeBill:
        if type(bill_date) is not date:
            raise BillError("BILL_FORMAT_UNSUPPORTED")
        try:
            status, body = await self._payment_provider.signed_request(
                "GET", f"/v3/bill/tradebill?bill_date={bill_date.isoformat()}&bill_type=ALL"
            )
        except PaymentError as error:
            raise BillError(
                "BILL_VERIFICATION_FAILED"
                if error.code == "PAYMENT_VERIFICATION_FAILED"
                else "BILL_UNAVAILABLE"
            ) from None
        if status == 400 and body.get("code") == "NO_STATEMENT_EXIST":
            return TradeBill(bill_date, (), None, None, no_statement=True)
        if status == 400 and body.get("code") == "STATEMENT_CREATING":
            raise BillError("BILL_NOT_READY")
        if status != 200:
            raise BillError("BILL_UNAVAILABLE")
        digest = body.get("hash_value")
        if (
            body.get("hash_type") != "SHA1"
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-fA-F0-9]{40}", digest)
        ):
            raise BillError("BILL_VERIFICATION_FAILED")
        url = body.get("download_url")
        validated_download_path(url)
        assert isinstance(url, str)
        raw = await self._payment_provider.download_trade_bill(url, digest)
        entries = parse_trade_bill(
            raw, bill_date=bill_date, mchid=self._payment_provider.bill_merchant_id
        )
        return TradeBill(bill_date, entries, hashlib.sha256(raw).hexdigest(), digest.lower())
