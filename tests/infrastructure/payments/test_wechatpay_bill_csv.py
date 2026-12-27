"""Synthetic statements: every value is fictitious and no channel calls are made."""

import csv
import io
from datetime import date, timedelta

import pytest

from ecommerce_agent.commerce.trade_bills import BillError

DAY = date(2026, 9, 12)
HEADER = [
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
SUMMARY = [
    "总交易单数",
    "应结订单总金额",
    "退款总金额",
    "充值券退款总金额",
    "手续费总金额",
    "订单总金额",
    "申请退款总金额",
]


def row(**changes: str) -> list[str]:
    values = dict.fromkeys(HEADER, "")
    values.update(
        {
            "交易时间": "2026-09-12 12:30:45",
            "公众账号ID": "wxother123",
            "商户号": "1900000109",
            "特约商户号": "0",
            "微信订单号": "4200000123456789",
            "商户订单号": "other-shop_01",
            "用户标识": "never-retain-openid",
            "交易类型": "JSAPI",
            "交易状态": "SUCCESS",
            "付款银行": "never-retain-bank",
            "货币种类": "CNY",
            "应结订单金额": "9.00",
            "代金券金额": "1.00",
            "微信退款单号": "0",
            "商户退款单号": "0",
            "退款金额": "0.00",
            "充值券退款金额": "0.00",
            "商品名称": "never-retain-product",
            "商户数据包": "never-retain-attach",
            "手续费": "0.05",
            "费率": "0.60%",
            "订单金额": "10.00",
            "申请退款金额": "0.00",
        }
    )
    values.update(changes)
    return ["`" + values[name] for name in HEADER]


def refund_row(**changes: str) -> list[str]:
    return row(
        **(
            {
                "交易状态": "REFUND",
                "微信退款单号": "5030000123456789",
                "商户退款单号": "external_refund-1",
                "退款金额": "4.00",
                "申请退款金额": "5.00",
                "手续费": "-0.02",
                "订单金额": "0.00",
                "应结订单金额": "0.00",
                "代金券金额": "0.00",
                "退款类型": "ORIGINAL",
                "退款状态": "PROCESSING",
            }
            | changes
        )
    )


def statement(rows: list[list[str]] | None = None, *, totals: list[str] | None = None) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    writer.writerow(HEADER)
    writer.writerows([row()] if rows is None else rows)
    writer.writerow(SUMMARY)
    writer.writerow(
        [
            "`" + value
            for value in (
                ["1", "9.00", "0.00", "0.00", "0.05", "10.00", "0.00"] if totals is None else totals
            )
        ]
    )
    return stream.getvalue().encode("utf-8-sig")


def parse(raw: bytes) -> object:
    from ecommerce_agent.infrastructure.payments.wechatpay_bill_csv import parse_trade_bill

    return parse_trade_bill(raw, bill_date=DAY, mchid="1900000109")


def test_projects_coupon_inclusive_amount_and_discards_personal_fields() -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bill_csv import parse_trade_bill

    entries = parse_trade_bill(statement(), bill_date=DAY, mchid="1900000109")
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.kind, entry.amount_minor, entry.fee_minor) == ("payment", 1000, 5)
    assert entry.trade_no == "other-shop_01"
    assert entry.appid == "wxother123" and entry.trade_type == "JSAPI"
    assert entry.occurred_at.utcoffset() == timedelta(hours=8)
    assert "never-retain" not in repr(entry)


def test_refund_uses_application_amount_and_historical_status() -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bill_csv import parse_trade_bill

    entries = parse_trade_bill(
        statement(
            [row(), refund_row()],
            totals=[
                "2",
                "9.00",
                "4.00",
                "0.00",
                "0.03",
                "10.00",
                "5.00",
            ],
        ),
        bill_date=DAY,
        mchid="1900000109",
    )
    assert (entries[1].kind, entries[1].amount_minor, entries[1].fee_minor) == ("refund", 500, -2)
    assert entries[1].refund_status == "PROCESSING"


@pytest.mark.parametrize(
    "changes",
    [
        {"订单金额": "NaN"},
        {"订单金额": "1e2"},
        {"订单金额": "10.001"},
        {"订单金额": "-10.00"},
        {"订单金额": "+10.00"},
        {"订单金额": " 10.00"},
        {"货币种类": "USD"},
        {"交易时间": "2026-09-11 12:30:45"},
        {"交易时间": "2026-09-12T12:30:45"},
        {"交易状态": "OTHER"},
        {"商户订单号": "bad\nvalue"},
        {"退款状态": "SUCCESS"},
    ],
)
def test_rejects_invalid_or_inconsistent_row(changes: dict[str, str]) -> None:
    with pytest.raises(BillError, match="BILL_FORMAT_UNSUPPORTED"):
        parse(statement([row(**changes)]))


@pytest.mark.parametrize("changes", [{"商户号": "1900000110"}, {"特约商户号": "12345678"}])
def test_rejects_foreign_merchant(changes: dict[str, str]) -> None:
    with pytest.raises(BillError, match="BILL_SCOPE_CONFLICT"):
        parse(statement([row(**changes)]))


@pytest.mark.parametrize("column", range(7))
def test_summary_all_columns_must_match(column: int) -> None:
    totals = ["1", "9.00", "0.00", "0.00", "0.05", "10.00", "0.00"]
    totals[column] = "2" if column == 0 else "999.00"
    with pytest.raises(BillError, match="BILL_FORMAT_UNSUPPORTED"):
        parse(statement(totals=totals))


@pytest.mark.parametrize(
    "mutation",
    [
        "no_summary",
        "extra_summary",
        "extra_row",
        "missing_amount",
        "duplicate",
        "unprefixed",
        "utf8",
        "field_size",
        "multiline",
    ],
)
def test_strict_document_structure(mutation: str) -> None:
    raw = statement()
    if mutation == "no_summary":
        raw = raw[: raw.index("总交易单数".encode())]
    elif mutation == "extra_summary":
        raw += raw[raw.index("总交易单数".encode()) :]
    elif mutation == "extra_row":
        raw += b"`unexpected\r\n"
    elif mutation == "missing_amount":
        raw = raw.replace("订单金额,申请退款金额".encode(), "未知金额,申请退款金额".encode())
    elif mutation == "duplicate":
        raw = statement(
            [row(), row()], totals=["2", "18.00", "0.00", "0.00", "0.10", "20.00", "0.00"]
        )
    elif mutation == "unprefixed":
        raw = raw.replace(b"`2026-", b"2026-")
    elif mutation == "utf8":
        raw += b"\xff"
    elif mutation == "field_size":
        raw = statement([row(**{"商品名称": "x" * 5000})])
    elif mutation == "multiline":
        raw = statement([row(**{"商品名称": "x\ny"})])
    with pytest.raises(BillError):
        parse(raw)


@pytest.mark.parametrize("state", ["REFUND", "REVOKED"])
def test_refund_only_statement_can_have_negative_fee_summary(state: str) -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bill_csv import parse_trade_bill

    entries = parse_trade_bill(
        statement(
            [refund_row(**{"交易状态": state})],
            totals=[
                "1",
                "0.00",
                "4.00",
                "0.00",
                "-0.02",
                "0.00",
                "5.00",
            ],
        ),
        bill_date=DAY,
        mchid="1900000109",
    )
    assert entries[0].kind == ("refund" if state == "REFUND" else "reversal")
    assert entries[0].fee_minor == -2


def test_duplicate_refund_identity_is_rejected_even_with_different_kind() -> None:
    with pytest.raises(BillError, match="BILL_FORMAT_UNSUPPORTED"):
        parse(
            statement(
                [refund_row(), refund_row(**{"交易状态": "REVOKED"})],
                totals=[
                    "2",
                    "0.00",
                    "8.00",
                    "0.00",
                    "-0.04",
                    "0.00",
                    "10.00",
                ],
            )
        )


def test_maximum_row_boundary() -> None:
    from ecommerce_agent.infrastructure.payments.wechatpay_bill_csv import parse_trade_bill

    rows = [
        row(**{"商户订单号": f"order_{i}", "微信订单号": str(4200000000000 + i)})
        for i in range(20_000)
    ]
    raw = statement(
        rows,
        totals=[
            "20000",
            "180000.00",
            "0.00",
            "0.00",
            "1000.00",
            "200000.00",
            "0.00",
        ],
    )
    assert len(parse_trade_bill(raw, bill_date=DAY, mchid="1900000109")) == 20_000
    rows.append(row(**{"商户订单号": "overflow", "微信订单号": "420000000000000"}))
    with pytest.raises(BillError, match="BILL_TOO_LARGE"):
        parse(statement(rows))


def test_parser_has_independent_byte_bound() -> None:
    with pytest.raises(BillError, match="BILL_TOO_LARGE"):
        parse(b"x" * (20 * 1024 * 1024 + 1))
