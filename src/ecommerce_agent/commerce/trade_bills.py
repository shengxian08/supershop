"""Authenticated, minimal channel statement facts; no raw channel customer data."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol

BillFailure = Literal[
    "BILL_UNAVAILABLE",
    "BILL_NOT_READY",
    "BILL_VERIFICATION_FAILED",
    "BILL_FORMAT_UNSUPPORTED",
    "BILL_TOO_LARGE",
    "BILL_SCOPE_CONFLICT",
    "BILL_STORAGE_UNAVAILABLE",
    "BILL_CONFLICT",
    "BILL_CAPACITY",
    "BILL_INVALID",
]


class BillError(Exception):
    def __init__(self, code: BillFailure) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class BillEntry:
    kind: Literal["payment", "refund", "reversal"]
    trade_no: str
    transaction_id: str
    refund_no: str | None
    channel_refund_id: str | None
    occurred_at: datetime
    amount_minor: int
    fee_minor: int
    currency: Literal["CNY"]
    refund_status: Literal["SUCCESS", "PROCESSING", "FAIL", "CHANGE"] | None
    trade_type: str
    appid: str


@dataclass(frozen=True, slots=True)
class TradeBill:
    bill_date: date
    entries: tuple[BillEntry, ...]
    sha256: str | None
    channel_sha1: str | None
    no_statement: bool = False


class TradeBillProvider(Protocol):
    @property
    def key(self) -> str: ...

    @property
    def account_key(self) -> str: ...

    async def download(self, bill_date: date) -> TradeBill: ...
