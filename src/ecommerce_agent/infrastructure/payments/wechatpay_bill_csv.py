"""Strict API v3 ALL projection (official 27-column format, 2026-01-16).

https://pay.wechatpay.cn/doc/v3/merchant/4013071246
Refund times/statuses describe acceptance and the historical statement snapshot.
Only minimal reconciliation facts escape this parser; raw rows are never persisted.
"""

import csv
import io
import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal, cast

from ecommerce_agent.commerce.trade_bills import BillEntry, BillError

MAX_BILL_BYTES = 20 * 1024 * 1024
MAX_BILL_ROWS = 20_000
_FIELD_LIMIT = 4096
_LINE_LIMIT = 16_384
_CHINA = timezone(timedelta(hours=8))
_HEADER = [
    "交易时间",
    "公众账号ID",
    "商户号",
    "特约商户号",
    "设备号",
    "微信订单号",
    "商户订单号",
    "用户标识",
    "交易类型",
    "交易状态",
    "付款银行",
    "货币种类",
    "应结订单金额",
    "代金券金额",
    "微信退款单号",
    "商户退款单号",
    "退款金额",
    "充值券退款金额",
    "退款类型",
    "退款状态",
    "商品名称",
    "商户数据包",
    "手续费",
    "费率",
    "订单金额",
    "申请退款金额",
    "费率备注",
]
_SUMMARY = [
    "总交易单数",
    "应结订单总金额",
    "退款总金额",
    "充值券退款总金额",
    "手续费总金额",
    "订单总金额",
    "申请退款总金额",
]
_TOTAL_COLUMNS = (
    "应结订单金额",
    "退款金额",
    "充值券退款金额",
    "手续费",
    "订单金额",
    "申请退款金额",
)


def _invalid() -> BillError:
    return BillError("BILL_FORMAT_UNSUPPORTED")


def _money(value: str, *, signed: bool = False) -> int:
    if not re.fullmatch(
        r"-?(?:0|[1-9][0-9]{0,15})\.[0-9]{2}" if signed else r"(?:0|[1-9][0-9]{0,15})\.[0-9]{2}",
        value,
    ):
        raise _invalid()
    whole, fraction = value.lstrip("-").split(".")
    result = int(whole) * 100 + int(fraction)
    if value.startswith("-"):
        if result == 0:
            raise _invalid()
        result = -result
    return result


def _identifier(value: str, maximum: int = 64, *, numeric: bool = False) -> str:
    if not 1 <= len(value) <= maximum or not re.fullmatch(
        r"[0-9]+" if numeric else r"[A-Za-z0-9_\-|*@]+",
        value,
    ):
        raise _invalid()
    return value


def _cells(line: str, *, data: bool) -> list[str]:
    if len(line) > _LINE_LIMIT:
        raise BillError("BILL_TOO_LARGE")
    try:
        cells = next(csv.reader([line], strict=True))
    except (csv.Error, StopIteration):
        raise _invalid() from None
    if any(len(cell) > _FIELD_LIMIT for cell in cells):
        raise BillError("BILL_TOO_LARGE")
    if any(any(ord(char) < 32 or ord(char) == 127 for char in cell) for cell in cells):
        raise _invalid()
    if data:
        if any(not cell.startswith("`") for cell in cells):
            raise _invalid()
        cells = [cell[1:] for cell in cells]
    return cells


def parse_trade_bill(raw: bytes, *, bill_date: date, mchid: str) -> tuple[BillEntry, ...]:
    """Validate the complete statement and its summary before returning any facts."""
    if len(raw) > MAX_BILL_BYTES:
        raise BillError("BILL_TOO_LARGE")
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeError:
        raise _invalid() from None
    lines = io.StringIO(text, newline=None)
    if _cells(lines.readline(), data=False) != _HEADER:
        raise _invalid()
    entries: list[BillEntry] = []
    sums = [0] * len(_TOTAL_COLUMNS)
    seen: set[tuple[str, str]] = set()
    summary_found = False
    for line in lines:
        cells = _cells(line, data=False)
        if cells == _SUMMARY:
            summary_found = True
            break
        if len(entries) >= MAX_BILL_ROWS:
            raise BillError("BILL_TOO_LARGE")
        cells = _cells(line, data=True)
        if len(cells) != len(_HEADER):
            raise _invalid()
        row = dict(zip(_HEADER, cells, strict=True))
        if row["商户号"] != mchid or row["特约商户号"] != "0":
            raise BillError("BILL_SCOPE_CONFLICT")
        if row["货币种类"] != "CNY":
            raise _invalid()
        try:
            occurred_at = datetime.strptime(row["交易时间"], "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=_CHINA
            )
        except ValueError:
            raise _invalid() from None
        if (
            occurred_at.date() != bill_date
            or occurred_at.strftime("%Y-%m-%d %H:%M:%S") != row["交易时间"]
        ):
            raise _invalid()
        amounts = [_money(row[column], signed=column == "手续费") for column in _TOTAL_COLUMNS]
        _money(row["代金券金额"])
        for index, amount in enumerate(amounts):
            sums[index] += amount
        trade_no = _identifier(row["商户订单号"], 32)
        transaction_id = _identifier(row["微信订单号"], numeric=True)
        appid = _identifier(row["公众账号ID"], 32)
        trade_type = _identifier(row["交易类型"], 32)
        state = row["交易状态"]
        refund_no = channel_refund_id = None
        refund_status: Literal["SUCCESS", "PROCESSING", "FAIL", "CHANGE"] | None = None
        kind: Literal["payment", "refund", "reversal"]
        if state == "SUCCESS":
            kind = "payment"
            amount_minor = amounts[4]
            if (
                row["微信退款单号"] != "0"
                or row["商户退款单号"] != "0"
                or row["退款状态"]
                or row["退款类型"]
                or any(amounts[i] for i in (1, 2, 5))
                or amounts[3] < 0
            ):
                raise _invalid()
            identifiers = (("payment_trade", trade_no), ("payment_transaction", transaction_id))
        elif state in {"REFUND", "REVOKED"}:
            kind = "refund" if state == "REFUND" else "reversal"
            amount_minor = amounts[5]
            refund_no = _identifier(row["商户退款单号"])
            channel_refund_id = _identifier(row["微信退款单号"], numeric=True)
            if (
                refund_no == "0"
                or channel_refund_id == "0"
                or amounts[0]
                or amounts[4]
                or amounts[3] > 0
                or _money(row["代金券金额"])
                or row["退款状态"] not in {"SUCCESS", "PROCESSING", "FAIL", "CHANGE"}
            ):
                raise _invalid()
            refund_status = cast(
                Literal["SUCCESS", "PROCESSING", "FAIL", "CHANGE"], row["退款状态"]
            )
            identifiers = (("refund_no", refund_no), ("channel_refund", channel_refund_id))
        else:
            raise _invalid()
        if (
            amount_minor <= 0
            or amount_minor > 2_147_483_647
            or any(item in seen for item in identifiers)
        ):
            raise _invalid()
        seen.update(identifiers)
        entries.append(
            BillEntry(
                kind,
                trade_no,
                transaction_id,
                refund_no,
                channel_refund_id,
                occurred_at,
                amount_minor,
                amounts[3],
                "CNY",
                refund_status,
                trade_type,
                appid,
            )
        )
    if not summary_found:
        raise _invalid()
    totals = _cells(lines.readline(), data=True)
    if (
        len(totals) != len(_SUMMARY)
        or not re.fullmatch(r"0|[1-9][0-9]{0,5}", totals[0])
        or int(totals[0]) != len(entries)
    ):
        raise _invalid()
    for index, value in enumerate(totals[1:]):
        if _money(value, signed=index == 3) != sums[index]:
            raise _invalid()
    if lines.read():
        raise _invalid()
    return tuple(entries)
