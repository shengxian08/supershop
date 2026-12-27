"""Merchant payment checks query the channel; they cannot create or close trades."""

import asyncio
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, field_validator

from ecommerce_agent.commerce.aftersales import AfterSaleProduct
from ecommerce_agent.commerce.payments import (
    PaymentError,
    PaymentFailure,
    PaymentProvider,
    PaymentState,
    PaymentWork,
    ProviderSnapshot,
)
from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry


class SubmitPaymentRecheck(PurchaseModel):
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


class ManagedPayment(PurchaseModel):
    payment_id: UUID
    order_id: UUID
    order_no: str
    state: PaymentState
    order_status: str
    amount_minor: int
    currency: Literal["CNY"]
    reservation_status: Literal["held", "released", "consumed"]
    transaction_id: str | None
    created_at: datetime
    expires_at: datetime
    updated_at: datetime
    failure_code: PaymentFailure | None
    submitted: bool
    cancel_requested: bool
    provider_matches: bool
    recheck_pending: bool
    next_recheck_at: datetime | None
    products: tuple[AfterSaleProduct, ...] = Field(default=(), max_length=50)


class ManagedPaymentPage(PurchaseModel):
    items: tuple[ManagedPayment, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: str | None


class PaymentRecheck(PurchaseModel):
    operation_id: UUID
    client_request_id: UUID
    payment_id: UUID
    reason: str = Field(repr=False)
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    outcome: Literal["paid", "closed", "unresolved", "failed", "cancelled", "superseded"] | None
    payment_state: PaymentState | None
    observed_state: Literal["missing", "open", "processing", "paid", "closed", "review"] | None
    failure_code: PaymentFailure | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class ManagedPaymentDetail(PurchaseModel):
    payment: ManagedPayment
    rechecks: tuple[PaymentRecheck, ...] = Field(max_length=20)


@dataclass(frozen=True, slots=True)
class PaymentReviewWork:
    payment: PaymentWork
    operation_id: UUID
    actor: PurchaseScope


class PaymentReviewRepository(Protocol):
    async def list(
        self,
        who: PurchaseScope,
        provider_key: str | None,
        state: PaymentState | None = "review",
        cursor: UUID | None = None,
    ) -> ManagedPaymentPage: ...
    async def get(
        self,
        who: PurchaseScope,
        payment_id: UUID,
        provider_key: str | None,
    ) -> ManagedPaymentDetail: ...
    async def submit(
        self,
        who: PurchaseScope,
        payment_id: UUID,
        input: SubmitPaymentRecheck,
        trace_id: UUID,
        provider_key: str | None,
    ) -> PaymentRecheck: ...
    async def recheck(
        self,
        who: PurchaseScope,
        payment_id: UUID,
        request_id: UUID,
    ) -> PaymentRecheck: ...
    async def claim(self, provider_key: str) -> PaymentReviewWork | None: ...
    async def complete(self, work: PaymentReviewWork, snapshot: ProviderSnapshot) -> None: ...
    async def fail(self, work: PaymentReviewWork, code: PaymentFailure) -> None: ...


class PaymentReviewService:
    def __init__(
        self,
        repository: PaymentReviewRepository,
        provider: PaymentProvider | None,
        *,
        deadline_seconds: float = 20,
    ) -> None:
        if not 0 < deadline_seconds <= 30:
            raise ValueError("Payment review deadline must fit within the lease.")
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
                snapshot = await self.provider.query(work.payment.command)
                await self.repository.complete(work, snapshot)
        except TimeoutError:
            await self.repository.fail(work, "PAYMENT_UNAVAILABLE")
        except PaymentError as error:
            await self.repository.fail(work, error.code)
        return True

    @asynccontextmanager
    async def worker(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async with managed_workers(
            BackgroundWorker.PAYMENT_REVIEW, self.tick, telemetry=telemetry, interval=2, burst=20
        ):
            yield
