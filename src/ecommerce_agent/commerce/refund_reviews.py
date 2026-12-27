"""Merchant refund checks query the channel; they cannot create or close trades."""

import asyncio
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, field_validator

from ecommerce_agent.commerce.aftersales import (
    AfterSaleProduct,
    CaseState,
    RefundError,
    RefundFailure,
    RefundProvider,
    RefundSnapshot,
    RefundState,
    RefundWork,
)
from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope, scope
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry
from ecommerce_agent.security.actor import ActorContext


class SubmitRefundRecheck(PurchaseModel):
    client_request_id: UUID
    reason: str = Field(strict=True, min_length=1, max_length=200, repr=False)

    @field_validator("reason")
    @classmethod
    def reason_text(cls, value: str) -> str:
        # Validate before whitespace normalization so hidden control characters never survive.
        if any(unicodedata.category(c).startswith("C") for c in value):
            raise ValueError("Invalid review reason")
        value = " ".join(value.split())
        if not value:
            raise ValueError("Invalid review reason")
        return value


class ManagedRefund(PurchaseModel):
    refund_id: UUID
    case_id: UUID
    order_id: UUID
    order_no: str
    state: RefundState
    case_status: CaseState
    order_status: str
    amount_minor: int
    currency: Literal["CNY"]
    submitted: bool
    provider_matches: bool
    failure_code: RefundFailure | None
    created_at: datetime
    updated_at: datetime
    recheck_pending: bool
    next_recheck_at: datetime | None
    notification_pending: int
    notification_failed: int
    last_notification_at: datetime | None
    needs_attention: bool
    products: tuple[AfterSaleProduct, ...] = Field(default=(), max_length=50)


class ManagedRefundPage(PurchaseModel):
    items: tuple[ManagedRefund, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: str | None


class RefundRecheck(PurchaseModel):
    operation_id: UUID
    client_request_id: UUID
    refund_id: UUID
    reason: str = Field(repr=False)
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    outcome: Literal["refunded", "unresolved", "failed", "cancelled", "superseded"] | None
    refund_state: RefundState | None
    observed_state: Literal["missing", "processing", "succeeded", "closed", "abnormal"] | None
    failure_code: RefundFailure | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RefundNotificationView(PurchaseModel):
    notification_id: UUID
    status: Literal["pending", "done", "failed"]
    hint: Literal["succeeded", "closed", "abnormal"]
    attempts: int = Field(ge=0, le=3)
    failure_code: RefundFailure | None
    created_at: datetime
    updated_at: datetime
    next_attempt_at: datetime | None


class ManagedRefundDetail(PurchaseModel):
    refund: ManagedRefund
    rechecks: tuple[RefundRecheck, ...] = Field(max_length=20)
    rechecks_has_more: bool
    notifications: tuple[RefundNotificationView, ...] = Field(max_length=20)
    notifications_has_more: bool


@dataclass(frozen=True, slots=True)
class RefundReviewWork:
    refund: RefundWork
    operation_id: UUID
    actor: PurchaseScope
    provider_key: str


class RefundReviewRepository(Protocol):
    async def list(
        self,
        who: PurchaseScope,
        provider_key: str | None,
        state: Literal[
            "attention", "all", "queued", "processing", "succeeded", "review"
        ] = "attention",
        cursor: UUID | None = None,
    ) -> ManagedRefundPage: ...
    async def get(
        self,
        who: PurchaseScope,
        refund_id: UUID,
        provider_key: str | None,
    ) -> ManagedRefundDetail: ...
    async def get_by_order_no(
        self, who: PurchaseScope, order_no: str, provider_key: str | None,
    ) -> ManagedRefundDetail: ...
    async def submit(
        self,
        who: PurchaseScope,
        refund_id: UUID,
        input: SubmitRefundRecheck,
        trace_id: UUID,
        provider_key: str | None,
    ) -> RefundRecheck: ...
    async def recheck(
        self,
        who: PurchaseScope,
        refund_id: UUID,
        request_id: UUID,
    ) -> RefundRecheck: ...
    async def claim(self, provider_key: str) -> RefundReviewWork | None: ...
    async def complete(self, work: RefundReviewWork, snapshot: RefundSnapshot) -> None: ...
    async def fail(self, work: RefundReviewWork, code: RefundFailure) -> None: ...


class ManagedRefundLookupService:
    """Only query safe refund review views; execution stays with existing case actions."""

    def __init__(self, repository: RefundReviewRepository) -> None:
        self.repository = repository
        self._provider_key: str | None = None

    def configure_provider(self, key: str | None) -> None:
        self._provider_key = key

    async def read(
        self, actor: ActorContext, *, refund_id: UUID | None, order_no: str | None,
    ) -> ManagedRefundDetail:
        who = scope(actor)
        if refund_id is not None:
            return await self.repository.get(who, refund_id, self._provider_key)
        assert order_no is not None
        return await self.repository.get_by_order_no(who, order_no, self._provider_key)


class RefundReviewService:
    def __init__(
        self,
        repository: RefundReviewRepository,
        provider: RefundProvider | None,
        *,
        deadline_seconds: float = 20,
    ) -> None:
        if not 0 < deadline_seconds <= 30:
            raise ValueError("Refund review deadline must fit within the lease.")
        self.repository, self.provider = repository, provider
        self._deadline = deadline_seconds

    @property
    def provider_key(self) -> str | None:
        return self.provider.key if self.provider is not None else None

    async def tick(self) -> bool:
        if self.provider is None:
            return False
        work = await self.repository.claim(self.provider.key)
        if work is None:
            return False
        try:
            async with asyncio.timeout(self._deadline):
                snapshot = await self.provider.query(work.refund.command)
                await self.repository.complete(work, snapshot)
        except TimeoutError:
            await self.repository.fail(work, "REFUND_UNAVAILABLE")
        except RefundError as error:
            await self.repository.fail(work, error.code)
        return True

    @asynccontextmanager
    async def worker(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async with managed_workers(
            BackgroundWorker.REFUND_REVIEW, self.tick, telemetry=telemetry, interval=2, burst=20
        ):
            yield
