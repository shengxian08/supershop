"""Payment contracts. Channel IO never owns a database transaction."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ecommerce_agent.commerce.purchasing import PurchaseScope

type PaymentState = Literal["creating", "open", "processing", "paid", "expired", "review"]
type PaymentFailure = Literal[
    "PAYMENT_UNAVAILABLE",
    "PAYMENT_NOT_FOUND",
    "PAYMENT_CONFLICT",
    "PAYMENT_INVALID",
    "PAYMENT_AMOUNT_UNSUPPORTED",
    "PAYMENT_VERIFICATION_FAILED",
    "PAYMENT_REVIEW_REQUIRED",
    "PAYMENT_STORAGE_UNAVAILABLE",
]


class PaymentError(Exception):
    def __init__(self, code: PaymentFailure) -> None:
        self.code = code
        super().__init__("Payment operation could not be completed.")


class StartPayment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    client_request_id: UUID


class PaymentView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    payment_id: UUID
    order_id: UUID
    provider: Literal["wechatpay"] = "wechatpay"
    state: PaymentState
    amount_minor: int
    currency: Literal["CNY"] = "CNY"
    code_url: str | None
    cancel_requested: bool
    expires_at: datetime
    updated_at: datetime
    failure_code: PaymentFailure | None


@dataclass(frozen=True, slots=True)
class PaymentCommand:
    payment_id: UUID
    amount_minor: int
    currency: str
    description: str
    expires_at: datetime

    @property
    def trade_no(self) -> str:
        return self.payment_id.hex


@dataclass(frozen=True, slots=True)
class ProviderSnapshot:
    state: Literal["missing", "open", "processing", "paid", "closed", "review"]
    trade_no: str
    amount_minor: int | None = None
    currency: str | None = None
    transaction_id: str | None = None
    code_url: str | None = field(default=None, repr=False)
    paid_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PaymentNotification:
    event_id: str
    trade_no: str
    transaction_id: str
    amount_minor: int
    currency: str
    digest: str


class PaymentProvider(Protocol):
    @property
    def key(self) -> str: ...
    async def create(self, command: PaymentCommand) -> ProviderSnapshot: ...
    async def query(self, command: PaymentCommand) -> ProviderSnapshot: ...
    async def close(self, command: PaymentCommand) -> ProviderSnapshot: ...
    def notification(
        self,
        raw: bytes,
        headers: list[tuple[str, str]],
    ) -> PaymentNotification: ...


@dataclass(frozen=True, slots=True)
class PaymentWork:
    command: PaymentCommand
    tenant_id: UUID
    order_id: UUID
    lease: UUID
    cancel_requested: bool
    submitted: bool
    has_code: bool = False


class PaymentRepository(Protocol):
    async def start(
        self, who: PurchaseScope, order_id: UUID, request_id: UUID, provider_key: str,
        *, account_key: str | None = None,
    ) -> PaymentView: ...
    async def get(self, who: PurchaseScope, order_id: UUID, provider_key: str) -> PaymentView: ...
    async def cancel(
        self, who: PurchaseScope, order_id: UUID, provider_key: str
    ) -> PaymentView: ...
    async def notify(self, provider_key: str, notice: PaymentNotification) -> bool: ...
    async def claim(self, provider_key: str) -> PaymentWork | None: ...
    async def mark_submitted(self, work: PaymentWork) -> bool: ...
    async def apply(self, work: PaymentWork, snapshot: ProviderSnapshot) -> None: ...
    async def fail(self, work: PaymentWork, code: PaymentFailure) -> None: ...
