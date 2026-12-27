"""Immutable daily trade comparisons; no money movement capabilities."""

import asyncio
import calendar
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, field_validator

from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope
from ecommerce_agent.commerce.trade_bills import (
    BillError,
    BillFailure,
    TradeBill,
    TradeBillProvider,
)
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry

SHANGHAI = timezone(timedelta(hours=8))
type EntryFilter = Literal["differences", "all"]
type BillIssue = Literal[
    "matched",
    "missing_local",
    "missing_channel",
    "amount_mismatch",
    "identity_mismatch",
    "state_mismatch",
    "date_mismatch",
    "undated_local",
    "unsupported_trade",
]


def bill_window(now: datetime) -> tuple[date, date]:
    local = now.astimezone(SHANGHAI)
    month = local.year * 12 + local.month - 1 - 3
    year, month_zero = divmod(month, 12)
    minimum = date(
        year, month_zero + 1, min(local.day, calendar.monthrange(year, month_zero + 1)[1])
    )
    return minimum, local.date() - timedelta(days=1 if local.hour >= 10 else 2)


class ReconciliationConfig(PurchaseModel):
    enabled: bool
    min_bill_date: date
    max_bill_date: date
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"


class SubmitReconciliation(PurchaseModel):
    client_request_id: UUID
    bill_date: date
    reason: str = Field(strict=True, min_length=1, max_length=200, repr=False)

    @field_validator("reason")
    @classmethod
    def reason_text(cls, value: str) -> str:
        if any(unicodedata.category(c).startswith("C") for c in value):
            raise ValueError("Invalid reconciliation reason")
        value = " ".join(value.split())
        if not value:
            raise ValueError("Invalid reconciliation reason")
        return value


class ReconciliationSummary(PurchaseModel):
    reconciliation_id: UUID
    bill_date: date
    state: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    outcome: Literal["balanced", "differences", "incomplete", "no_statement"] | None
    failure_code: BillFailure | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    total_count: int = Field(ge=0)
    matched_count: int = Field(ge=0)
    difference_count: int = Field(ge=0)
    undated_local_count: int = Field(ge=0)
    bill_payment_minor: int = Field(ge=0)
    bill_refund_minor: int = Field(ge=0)
    local_payment_minor: int = Field(ge=0)
    local_refund_minor: int = Field(ge=0)
    currency: Literal["CNY"] = "CNY"


class ReconciliationDetail(PurchaseModel):
    report: ReconciliationSummary
    client_request_id: UUID
    reason: str = Field(repr=False)
    snapshot_at: datetime | None
    sha256: str | None
    channel_sha1: str | None


class ReconciliationPage(PurchaseModel):
    items: tuple[ReconciliationSummary, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: UUID | None


class ReconciliationEntry(PurchaseModel):
    ordinal: int = Field(ge=1)
    kind: Literal["payment", "refund", "reversal"]
    issue: BillIssue
    trade_no: str = Field(max_length=100)
    refund_no: str | None = Field(max_length=100)
    order_no: str | None = Field(max_length=100)
    payment_id: UUID | None
    refund_id: UUID | None
    order_id: UUID | None
    channel_amount_minor: int | None = Field(ge=0)
    local_amount_minor: int | None = Field(ge=0)
    channel_state: str | None = Field(max_length=32)
    local_state: str | None = Field(max_length=32)
    occurred_at: datetime | None
    local_occurred_at: datetime | None
    fee_minor: int | None


class ReconciliationEntryPage(PurchaseModel):
    items: tuple[ReconciliationEntry, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: int | None


@dataclass(frozen=True, slots=True)
class ReconciliationWork:
    reconciliation_id: UUID
    actor: PurchaseScope
    lease: UUID
    provider_key: str
    account_key: str
    bill_date: date
    request_fingerprint: str


class ReconciliationRepository(Protocol):
    async def config(self, who: PurchaseScope) -> ReconciliationConfig: ...
    async def submit(
        self, who: PurchaseScope, input: SubmitReconciliation, trace_id: UUID
    ) -> ReconciliationDetail: ...
    async def recover(self, who: PurchaseScope, request_id: UUID) -> ReconciliationDetail: ...
    async def list(self, who: PurchaseScope, cursor: UUID | None = None) -> ReconciliationPage: ...
    async def get(self, who: PurchaseScope, reconciliation_id: UUID) -> ReconciliationDetail: ...
    async def entries(
        self,
        who: PurchaseScope,
        reconciliation_id: UUID,
        filter: EntryFilter = "differences",
        cursor: int | None = None,
    ) -> ReconciliationEntryPage: ...
    async def claim(self) -> ReconciliationWork | None: ...
    async def complete(self, work: ReconciliationWork, bill: TradeBill) -> None: ...
    async def fail(self, work: ReconciliationWork, code: BillFailure) -> None: ...


class ReconciliationService:
    def __init__(
        self,
        repository: ReconciliationRepository,
        provider: TradeBillProvider | None,
        *,
        deadline_seconds: float = 90,
    ) -> None:
        if not 0 < deadline_seconds <= 90:
            raise ValueError("Reconciliation deadline must fit within its independent lease")
        self.repository, self.provider = repository, provider
        self._deadline = deadline_seconds

    async def tick(self) -> bool:
        if self.provider is None:
            return False
        work = await self.repository.claim()
        if work is None:
            return False
        try:
            async with asyncio.timeout(self._deadline):
                if (
                    work.provider_key != self.provider.key
                    or work.account_key != self.provider.account_key
                ):
                    raise BillError("BILL_SCOPE_CONFLICT")
                bill = await self.provider.download(work.bill_date)
                await self.repository.complete(work, bill)
        except TimeoutError:
            await self.repository.fail(work, "BILL_UNAVAILABLE")
        except BillError as error:
            await self.repository.fail(work, error.code)
        return True

    @asynccontextmanager
    async def worker(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async with managed_workers(
            BackgroundWorker.TRADE_BILL, self.tick, telemetry=telemetry, interval=2, burst=1
        ):
            yield
