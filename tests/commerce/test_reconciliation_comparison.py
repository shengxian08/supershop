from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import uuid4

from ecommerce_agent.commerce.trade_bills import BillEntry, TradeBill
from ecommerce_agent.infrastructure.database.reconciliation_comparison import LocalEvent, compare

DAY = date(2026, 9, 11)
AT = datetime(2026, 9, 11, 4, tzinfo=UTC)


def event(kind: Literal["payment", "refund"] = "payment") -> LocalEvent:
    payment_id, refund_id = uuid4(), uuid4()
    return LocalEvent(
        kind,
        payment_id,
        refund_id if kind == "refund" else None,
        uuid4(),
        "ORDER-1",
        1234,
        "succeeded" if kind == "refund" else "paid",
        AT,
        "transaction",
        "refund-channel" if kind == "refund" else None,
        "provider",
        "account",
        True,
    )


def bill(
    local: LocalEvent, *, status: Literal["SUCCESS", "PROCESSING", "FAIL", "CHANGE"] = "SUCCESS"
) -> TradeBill:
    return TradeBill(
        DAY,
        (
            BillEntry(
                local.kind,
                local.payment_id.hex,
                "transaction",
                local.refund_id.hex if local.refund_id else None,
                local.channel_refund_id,
                AT,
                1234,
                -1,
                "CNY",
                status if local.kind == "refund" else None,
                "NATIVE",
                "app",
            ),
        ),
        "a" * 64,
        "b" * 40,
    )


def test_unknown_dates_are_coverage_not_missing_channel_or_daily_total() -> None:
    local = replace(event(), occurred_at=None)
    result = compare(TradeBill(DAY, (), None, None, True), [local], "provider", "account")
    assert result.outcome == "incomplete"
    assert result.entries[0].issue == "undated_local"
    assert result.local_payment_minor == 0
    matched = compare(bill(local), [local], "provider", "account")
    assert matched.outcome == "balanced"
    assert matched.entries[0].local_occurred_at is None
    assert matched.local_payment_minor == 1234


def test_historical_refund_processing_can_match_later_success() -> None:
    local = event("refund")
    result = compare(bill(local, status="PROCESSING"), [local], "provider", "account")
    assert result.entries[0].issue == "matched"
    result = compare(bill(local), [replace(local, state="processing")], "provider", "account")
    assert result.entries[0].issue == "state_mismatch"


def test_account_rotation_identity_amount_and_date_are_checked() -> None:
    local = event()
    assert compare(bill(local), [local], "rotated", "account").outcome == "balanced"
    for changed, issue in [
        (replace(local, account_key=None), "identity_mismatch"),
        (replace(local, amount_minor=100), "amount_mismatch"),
        (replace(local, occurred_at=AT - timedelta(days=1)), "date_mismatch"),
        (replace(local, transaction_id="wrong"), "identity_mismatch"),
    ]:
        assert compare(bill(local), [changed], "rotated", "account").entries[0].issue == issue


def test_missing_channel_and_unknown_channel_and_reversal() -> None:
    local = event()
    result = compare(TradeBill(DAY, (), None, None, True), [local], "provider", "account")
    assert result.outcome == "differences"
    assert result.entries[0].issue == "missing_channel"
    assert compare(bill(local), [], "provider", "account").entries[0].issue == "missing_local"
    original = bill(local)
    reversed_bill = replace(original, entries=(replace(original.entries[0], kind="reversal"),))
    assert (
        compare(reversed_bill, [local], "provider", "account").entries[0].issue
        == "unsupported_trade"
    )
