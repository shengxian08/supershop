"""Wechat Pay refunds bound to the original configured payment provider.

Only authenticated, matching channel facts leave this adapter. Customer reasons,
received accounts and channel error messages never enter commands or snapshots.
"""

import hashlib
import re
from typing import Any, Literal
from uuid import UUID

from ecommerce_agent.commerce.aftersales import RefundCommand, RefundError, RefundSnapshot
from ecommerce_agent.commerce.payments import PaymentError
from ecommerce_agent.commerce.refund_notifications import RefundNotification
from ecommerce_agent.core.settings import validate_refund_notify_url
from ecommerce_agent.infrastructure.payments.channel_time import channel_time
from ecommerce_agent.infrastructure.payments.wechatpay import WechatPayProvider

_PATH = "/v3/refund/domestic/refunds"
_STATES: dict[str, Literal["processing", "succeeded", "closed", "abnormal"]] = {
    "PROCESSING": "processing", "SUCCESS": "succeeded", "CLOSED": "closed", "ABNORMAL": "abnormal",
}


def _invalid() -> RefundError:
    return RefundError("REFUND_VERIFICATION_FAILED")


def _identifier(value: object) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 32
            or any(ord(char) < 33 or ord(char) > 126 for char in value)):
        raise _invalid()
    return value


def _command(command: RefundCommand) -> None:
    if (not isinstance(command.refund_id, UUID) or not isinstance(command.payment_id, UUID)
            or command.currency != "CNY" or type(command.total_minor) is not int
            or type(command.refund_minor) is not int
            or not 1 <= command.refund_minor <= command.total_minor <= 2_147_483_647):
        raise _invalid()
    _identifier(command.transaction_id)


def _snapshot(command: RefundCommand, body: dict[str, Any]) -> RefundSnapshot:
    if (body.get("out_refund_no") != command.refund_no
            or body.get("out_trade_no") != command.trade_no
            or body.get("transaction_id") != command.transaction_id):
        raise _invalid()
    channel_refund_id = _identifier(body.get("refund_id"))
    amount = body.get("amount")
    if (not isinstance(amount, dict) or type(amount.get("total")) is not int
            or type(amount.get("refund")) is not int
            or amount.get("total") != command.total_minor
            or amount.get("refund") != command.refund_minor
            or amount.get("currency") != command.currency):
        raise _invalid()
    status = body.get("status")
    if not isinstance(status, str) or status not in _STATES:
        raise _invalid()
    try:
        accepted_at = channel_time(body["create_time"]) if "create_time" in body else None
    except ValueError:
        raise _invalid() from None
    return RefundSnapshot(
        _STATES[status], command.refund_no, command.trade_no,
        command.total_minor, command.refund_minor, command.currency,
        command.transaction_id, channel_refund_id, accepted_at,
    )


class WechatRefundProvider:
    def __init__(
        self, payment_provider: WechatPayProvider, notification_url: str | None = None,
    ) -> None:
        if notification_url is not None:
            try:
                validate_refund_notify_url(notification_url)
            except ValueError:
                raise RefundError("REFUND_UNAVAILABLE") from None
        self._payment = payment_provider
        self._notification_url = notification_url

    @property
    def key(self) -> str:
        return self._payment.key

    @property
    def notification_url(self) -> str | None:
        return self._notification_url

    def notification(self, raw: bytes, headers: list[tuple[str, str]]) -> RefundNotification:
        try:
            event_id, event_type, body = self._payment.authenticated_notification(
                raw, headers, original_type="refund")
        except PaymentError:
            raise _invalid() from None
        states: dict[str, Literal["succeeded", "closed", "abnormal"]] = {
            "REFUND.SUCCESS": "succeeded", "REFUND.CLOSED": "closed", "REFUND.ABNORMAL": "abnormal",
        }
        if (len(event_id) > 36 or event_type not in states
                or body.get("refund_status") != event_type.removeprefix("REFUND.")):
            raise _invalid()
        refund_no = _identifier(body.get("out_refund_no"))
        trade_no = _identifier(body.get("out_trade_no"))
        if (not re.fullmatch(r"[a-f0-9]{32}", refund_no)
                or not re.fullmatch(r"[a-f0-9]{32}", trade_no)):
            raise _invalid()
        transaction_id = _identifier(body.get("transaction_id"))
        channel_refund_id = _identifier(body.get("refund_id"))
        amount = body.get("amount")
        if not isinstance(amount, dict):
            raise _invalid()
        total, refund, currency = amount.get("total"), amount.get("refund"), amount.get("currency")
        if (type(total) is not int or type(refund) is not int
                or not 1 <= refund <= total <= 2_147_483_647
                or ("currency" in amount and currency != "CNY")):
            raise _invalid()
        # The documented callback has no currency. Never infer one from configuration.
        return RefundNotification(
            event_id=event_id, digest=hashlib.sha256(raw).hexdigest(), refund_no=refund_no,
            trade_no=trade_no, transaction_id=transaction_id, channel_refund_id=channel_refund_id,
            total_minor=total, refund_minor=refund, state=states[event_type], currency=currency,
        )

    async def _request(
        self, method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        try:
            return await self._payment.signed_request(method, path, body)
        except PaymentError as exc:
            # Never expose payment errors, channel payloads or a raw exception chain.
            if exc.code == "PAYMENT_VERIFICATION_FAILED":
                raise _invalid() from None
            raise RefundError("REFUND_UNAVAILABLE") from None

    async def submit(self, command: RefundCommand) -> RefundSnapshot:
        _command(command)
        request_body: dict[str, object] = {
            "transaction_id": command.transaction_id,
            "out_refund_no": command.refund_no,
            "reason": "订单售后退款",
            "amount": {"refund": command.refund_minor, "total": command.total_minor,
                       "currency": command.currency},
        }
        if command.notify_url is not None:
            try:
                validate_refund_notify_url(command.notify_url)
            except ValueError:
                raise _invalid() from None
            request_body["notify_url"] = command.notify_url
        status, body = await self._request("POST", _PATH, request_body)
        if status != 200:
            raise RefundError("REFUND_UNAVAILABLE")
        return _snapshot(command, body)

    async def query(self, command: RefundCommand) -> RefundSnapshot:
        _command(command)
        status, body = await self._request("GET", f"{_PATH}/{command.refund_no}")
        if status == 404 and body.get("code") == "RESOURCE_NOT_EXISTS":
            # Only the documented signed query error is evidence that no refund exists.
            return RefundSnapshot("missing", command.refund_no, command.trade_no)
        if status != 200:
            raise RefundError("REFUND_UNAVAILABLE")
        return _snapshot(command, body)
