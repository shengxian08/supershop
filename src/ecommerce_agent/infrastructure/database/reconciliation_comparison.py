"""Pure comparison over the database transaction's bounded, consistent local snapshot."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from ecommerce_agent.commerce.reconciliations import SHANGHAI, BillIssue, ReconciliationEntry
from ecommerce_agent.commerce.trade_bills import BillEntry, TradeBill


@dataclass(frozen=True, slots=True)
class LocalEvent:
    kind: Literal["payment", "refund"]
    payment_id: UUID
    refund_id: UUID | None
    order_id: UUID
    order_no: str
    amount_minor: int
    state: str
    occurred_at: datetime | None
    transaction_id: str | None
    channel_refund_id: str | None
    provider_key: str
    account_key: str | None
    candidate: bool


@dataclass(frozen=True, slots=True)
class Comparison:
    entries: tuple[ReconciliationEntry, ...]
    outcome: Literal["balanced", "differences", "incomplete", "no_statement"]
    matched_count: int
    difference_count: int
    undated_local_count: int
    bill_payment_minor: int
    bill_refund_minor: int
    local_payment_minor: int
    local_refund_minor: int


def parse_id(value: str | None) -> UUID | None:
    try:
        return UUID(value) if value is not None else None
    except ValueError:
        return None


def account_matches(local: LocalEvent, provider: str, account: str) -> bool:
    return local.account_key == account if local.account_key else local.provider_key == provider


def _issue(channel: BillEntry, local: LocalEvent | None, provider: str, account: str) -> BillIssue:
    if channel.kind == "reversal" or channel.trade_type != "NATIVE":
        return "unsupported_trade"
    if local is None:
        return "missing_local"
    if (
        not account_matches(local, provider, account)
        or parse_id(channel.trade_no) != local.payment_id
        or channel.transaction_id != local.transaction_id
        or (channel.kind == "refund" and channel.channel_refund_id != local.channel_refund_id)
    ):
        return "identity_mismatch"
    if channel.amount_minor != local.amount_minor:
        return "amount_mismatch"
    if (
        local.occurred_at is not None
        and local.occurred_at.astimezone(SHANGHAI).date()
        != channel.occurred_at.astimezone(SHANGHAI).date()
    ):
        return "date_mismatch"
    if (channel.kind == "payment" and local.state != "paid") or (
        channel.kind == "refund"
        and channel.refund_status == "SUCCESS"
        and local.state != "succeeded"
    ):
        return "state_mismatch"
    return "matched"


def _entry(
    ordinal: int, issue: BillIssue, local: LocalEvent | None, channel: BillEntry | None
) -> ReconciliationEntry:
    assert local is not None or channel is not None
    return ReconciliationEntry(
        ordinal=ordinal,
        kind=channel.kind if channel else local.kind,  # type: ignore[union-attr]
        issue=issue,
        trade_no=channel.trade_no if channel else local.payment_id.hex,  # type: ignore[union-attr]
        refund_no=channel.refund_no
        if channel
        else (local.refund_id.hex if local and local.refund_id else None),
        order_no=local.order_no if local else None,
        payment_id=local.payment_id if local else None,
        refund_id=local.refund_id if local else None,
        order_id=local.order_id if local else None,
        channel_amount_minor=channel.amount_minor if channel else None,
        local_amount_minor=local.amount_minor if local else None,
        channel_state=(
            channel.refund_status
            if channel.kind == "refund"
            else "REVOKED"
            if channel.kind == "reversal"
            else "SUCCESS"
        )
        if channel
        else None,
        local_state=local.state if local else None,
        occurred_at=channel.occurred_at if channel else None,
        local_occurred_at=local.occurred_at if local else None,
        fee_minor=channel.fee_minor if channel else None,
    )


def compare(
    bill: TradeBill, locals: Sequence[LocalEvent], provider: str, account: str
) -> Comparison:
    payments = {item.payment_id: item for item in locals if item.kind == "payment"}
    refunds = {item.refund_id: item for item in locals if item.kind == "refund"}
    seen: set[tuple[str, UUID | None]] = set()
    entries: list[ReconciliationEntry] = []
    for channel in bill.entries:
        trade_id = parse_id(channel.trade_no)
        local = (
            refunds.get(parse_id(channel.refund_no))
            if channel.kind == "refund"
            else payments.get(trade_id)
            if trade_id is not None
            else None
        )
        if local:
            seen.add((local.kind, local.refund_id or local.payment_id))
        entries.append(
            _entry(len(entries) + 1, _issue(channel, local, provider, account), local, channel)
        )
    totals = {"payment": 0, "refund": 0}
    for local in locals:
        matched = (local.kind, local.refund_id or local.payment_id) in seen
        dated_today = (
            local.occurred_at is not None
            and local.occurred_at.astimezone(SHANGHAI).date() == bill.bill_date
        )
        if matched or (local.candidate and dated_today):
            totals[local.kind] += local.amount_minor
        if not matched and local.candidate:
            entries.append(
                _entry(
                    len(entries) + 1,
                    "missing_channel" if dated_today else "undated_local",
                    local,
                    None,
                )
            )
    matched_count = sum(e.issue == "matched" for e in entries)
    undated = sum(e.issue == "undated_local" for e in entries)
    differences = len(entries) - matched_count - undated
    return Comparison(
        tuple(entries),
        "differences"
        if differences
        else "incomplete"
        if undated
        else "no_statement"
        if bill.no_statement
        else "balanced",
        matched_count,
        differences,
        undated,
        sum(e.amount_minor for e in bill.entries if e.kind == "payment"),
        sum(e.amount_minor for e in bill.entries if e.kind == "refund"),
        totals["payment"],
        totals["refund"],
    )
