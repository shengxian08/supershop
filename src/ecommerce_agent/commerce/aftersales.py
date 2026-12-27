"""Whole-order aftersales contracts, separate from payment facts."""

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from ecommerce_agent.commerce.purchasing import (
    AfterSaleState,
    PurchaseLine,
    PurchaseModel,
    PurchaseOrder,
    PurchaseScope,
)
from ecommerce_agent.modules.catalog.management import ProductImageReference

type CaseState = AfterSaleState
type RefundState = Literal["queued", "processing", "succeeded", "review"]
type RefundFailure = Literal[
    "REFUND_UNAVAILABLE",
    "REFUND_VERIFICATION_FAILED",
    "REFUND_REVIEW_REQUIRED",
    "REFUND_STORAGE_UNAVAILABLE",
]
type Action = Literal[
    "approve", "reject", "accept_return", "withdraw", "ship_return", "resume_refund"
]
type ReceiptAction = Literal[
    "create", "approve", "reject", "accept_return", "withdraw", "ship_return", "resume_refund"
]


class RefundError(Exception):
    def __init__(self, code: RefundFailure) -> None:
        self.code = code
        super().__init__("Refund operation could not be completed.")


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    if any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError("Invalid aftersale text")
    value = " ".join(value.split())
    if not value:
        raise ValueError("Invalid aftersale text")
    return value


class AfterSaleInput(PurchaseModel):
    client_request_id: UUID
    reason: str = Field(strict=True, min_length=1, max_length=500, repr=False)
    _clean = field_validator("reason")(_text)


class AfterSaleAction(PurchaseModel):
    client_request_id: UUID
    expected_version: int = Field(strict=True, ge=1, le=9_000_000_000_000)
    action: Action
    note: str | None = Field(default=None, strict=True, min_length=1, max_length=500, repr=False)
    return_instructions: str | None = Field(
        default=None, strict=True, min_length=1, max_length=1000, repr=False
    )
    carrier: str | None = Field(default=None, strict=True, min_length=1, max_length=100, repr=False)
    tracking_no: str | None = Field(
        default=None, strict=True, pattern=r"^[A-Za-z0-9-]{1,100}$", repr=False
    )
    restock: bool | None = Field(default=None, strict=True)
    _clean = field_validator("note", "return_instructions", "carrier")(_text)

    @model_validator(mode="after")
    def fields_for_action(self) -> Self:
        allowed = {
            "approve": {"note", "return_instructions"},
            "reject": {"note"},
            "accept_return": {"note", "restock"},
            "withdraw": set(),
            "ship_return": {"carrier", "tracking_no"},
            "resume_refund": {"note"},
        }[self.action]
        required = allowed - {"return_instructions"}
        for name in {"note", "return_instructions", "carrier", "tracking_no", "restock"}:
            value = getattr(self, name)
            if (name not in allowed and name in self.model_fields_set) or (
                name in required and value is None
            ):
                raise ValueError("Invalid action fields")
        return self


class AfterSaleEvent(PurchaseModel):
    event_id: UUID
    action: Literal[
        "create",
        "approve",
        "reject",
        "accept_return",
        "withdraw",
        "ship_return",
        "resume_refund",
        "refund_processing",
        "refund_succeeded",
        "refund_review",
    ]
    actor_role: Literal["customer", "merchant", "system"]
    note: str | None = Field(repr=False)
    occurred_at: datetime


class AfterSaleProduct(PurchaseModel):
    product_id: UUID
    sku: str
    name: str
    quantity: int = Field(strict=True, ge=1, le=99)
    images: tuple[ProductImageReference, ...] = Field(default=(), max_length=8)


class AfterSaleSummary(PurchaseModel):
    case_id: UUID
    order_id: UUID
    order_no: str
    status: CaseState
    amount_minor: int
    currency: Literal["CNY"] = "CNY"
    refund_state: RefundState | None
    version: int
    created_at: datetime
    updated_at: datetime
    products: tuple[AfterSaleProduct, ...] = Field(default=(), max_length=50)
    cancelled_before_dispatch: bool = False


class AfterSaleView(AfterSaleSummary):
    order_status: str
    reason: str = Field(repr=False)
    return_required: bool
    return_instructions: str | None = Field(repr=False)
    carrier: str | None = Field(repr=False)
    tracking_no: str | None = Field(repr=False)
    merchant_note: str | None = Field(repr=False)
    restocked: bool
    refund_id: UUID | None
    failure_code: RefundFailure | None
    items: tuple[PurchaseLine, ...] = Field(max_length=50)


class AfterSalePage(PurchaseModel):
    items: tuple[AfterSaleSummary, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: UUID | None


class AfterSaleDetail(PurchaseModel):
    case: AfterSaleView
    events: tuple[AfterSaleEvent, ...] = Field(max_length=20)


class AfterSaleReceipt(PurchaseModel):
    client_request_id: UUID
    case_id: UUID
    action: ReceiptAction
    version: int
    result: AfterSaleDetail


@dataclass(frozen=True, slots=True)
class RefundCommand:
    refund_id: UUID
    payment_id: UUID
    transaction_id: str
    total_minor: int
    refund_minor: int
    currency: str
    notify_url: str | None = None

    @property
    def refund_no(self) -> str:
        return self.refund_id.hex

    @property
    def trade_no(self) -> str:
        return self.payment_id.hex


@dataclass(frozen=True, slots=True)
class RefundSnapshot:
    state: Literal["missing", "processing", "succeeded", "closed", "abnormal"]
    refund_no: str
    trade_no: str
    total_minor: int | None = None
    refund_minor: int | None = None
    currency: str | None = None
    transaction_id: str | None = None
    channel_refund_id: str | None = None
    accepted_at: datetime | None = None


class RefundProvider(Protocol):
    @property
    def key(self) -> str: ...
    async def submit(self, command: RefundCommand) -> RefundSnapshot: ...
    async def query(self, command: RefundCommand) -> RefundSnapshot: ...


@dataclass(frozen=True, slots=True)
class RefundWork:
    command: RefundCommand
    tenant_id: UUID
    order_id: UUID
    case_id: UUID
    lease: UUID
    submitted: bool
    actor: PurchaseScope


class AfterSaleRepository(Protocol):
    async def cancel_before_dispatch(
        self, who: PurchaseScope, order_id: UUID, request_id: UUID, trace_id: UUID,
        provider_key: str | None, refund_notify_url: str | None = None,
    ) -> PurchaseOrder: ...
    async def list(
        self, who: PurchaseScope, merchant: bool = False, cursor: UUID | None = None
    ) -> AfterSalePage: ...
    async def get(
        self, who: PurchaseScope, case_id: UUID, merchant: bool = False
    ) -> AfterSaleDetail: ...
    async def receipt(self, who: PurchaseScope, request_id: UUID) -> AfterSaleReceipt: ...
    async def create(
        self,
        who: PurchaseScope,
        order_id: UUID,
        body: AfterSaleInput,
        trace_id: UUID,
        provider_key: str | None,
    ) -> AfterSaleReceipt: ...
    async def action(
        self,
        who: PurchaseScope,
        case_id: UUID,
        body: AfterSaleAction,
        trace_id: UUID,
        provider_key: str | None,
        merchant: bool = False,
        refund_notify_url: str | None = None,
    ) -> AfterSaleReceipt: ...
    async def claim(self, provider_key: str) -> RefundWork | None: ...
    async def mark_submitted(self, work: RefundWork) -> bool: ...
    async def apply(self, work: RefundWork, snapshot: RefundSnapshot) -> None: ...
    async def fail(self, work: RefundWork, code: RefundFailure) -> None: ...
