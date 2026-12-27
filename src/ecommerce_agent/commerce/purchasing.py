"""Explicit buying commands and immutable order snapshots, independent of transport."""

import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from ecommerce_agent.modules.catalog.management import ProductImageReference
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry
from ecommerce_agent.security.actor import ActorContext

type PurchaseErrorCode = Literal[
    "PURCHASE_FORBIDDEN",
    "PURCHASE_NOT_FOUND",
    "PURCHASE_CONFLICT",
    "CART_CHANGED",
    "CHECKOUT_CHANGED",
    "CART_EMPTY",
    "PRODUCT_UNAVAILABLE",
    "STOCK_INSUFFICIENT",
    "STOCK_CHANGED",
    "INVALID_PURCHASE",
    "PURCHASE_CAPACITY",
    "ORDER_STATE_CONFLICT",
    "PURCHASE_STORAGE_UNAVAILABLE",
    "PAYMENT_IN_PROGRESS",
]


type PurchaseRejectionReason = Literal["intent", "quantity", "product", "amount"]


class PurchaseError(Exception):
    def __init__(
        self,
        code: PurchaseErrorCode,
        *,
        reason: PurchaseRejectionReason | None = None,
    ) -> None:
        self.code = code
        self.reason = reason
        super().__init__("Commerce operation could not be completed.")


class PurchaseModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class InventoryView(PurchaseModel):
    product_id: UUID
    on_hand: int = Field(strict=True, ge=0, le=1_000_000_000)
    reserved: int = Field(strict=True, ge=0, le=1_000_000_000)
    available: int = Field(strict=True, ge=0, le=1_000_000_000)
    version: int = Field(strict=True, ge=0, le=9_000_000_000_000)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.on_hand - self.reserved != self.available:
            raise ValueError("Invalid stock counters")
        return self


def clean(value: str) -> str:
    value = value.strip()
    if not value or any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError("Invalid commerce text")
    return value


class InventoryAdjustment(PurchaseModel):
    client_request_id: UUID
    expected_version: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    delta: int = Field(strict=True, ge=-1_000_000, le=1_000_000)
    reason: str = Field(strict=True, min_length=1, max_length=200, repr=False)

    @field_validator("reason")
    @classmethod
    def reason_text(cls, value: str) -> str:
        return clean(value)

    @field_validator("delta")
    @classmethod
    def nonzero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Stock adjustment must change stock")
        return value


class InventoryEvent(PurchaseModel):
    event_id: UUID
    product_id: UUID
    operation: Literal["adjust", "reserve", "release", "consume", "return"]
    order_no: str | None
    delta_on_hand: int
    delta_reserved: int
    on_hand: int
    reserved: int
    version: int
    reason: str | None = Field(repr=False)
    occurred_at: datetime


class CartLine(PurchaseModel):
    product_id: UUID
    sku: str
    name: str
    quantity: int = Field(strict=True, ge=1, le=99)
    unit_price_minor: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    currency: str = Field(pattern="^[A-Z]{3}$")
    line_total_minor: int = Field(strict=True, ge=0)
    available_quantity: int = Field(strict=True, ge=0)
    purchasable: bool
    images: tuple[ProductImageReference, ...] = Field(default=(), max_length=8)


class CartView(PurchaseModel):
    version: int
    items: tuple[CartLine, ...] = Field(max_length=50)
    currency: str | None
    total_amount_minor: int | None
    quote_digest: str = Field(pattern="^[0-9a-f]{64}$")


class CartChange(PurchaseModel):
    client_request_id: UUID
    expected_version: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    product_id: UUID
    quantity: int = Field(strict=True, ge=0, le=99)


class ShippingAddress(PurchaseModel):
    recipient: str = Field(strict=True, min_length=1, max_length=80, repr=False)
    phone: str = Field(strict=True, min_length=1, max_length=40, repr=False)
    country: str = Field(strict=True, pattern="^[A-Z]{2}$")
    region: str = Field(strict=True, min_length=1, max_length=120, repr=False)
    city: str = Field(strict=True, min_length=1, max_length=120, repr=False)
    address_line: str = Field(strict=True, min_length=1, max_length=300, repr=False)
    postal_code: str = Field(strict=True, max_length=32, repr=False)

    @field_validator("recipient", "phone", "region", "city", "address_line")
    @classmethod
    def valid_text(cls, value: str) -> str:
        return clean(value)

    @field_validator("postal_code")
    @classmethod
    def optional_text(cls, value: str) -> str:
        return clean(value) if value else value


class CheckoutInput(PurchaseModel):
    client_request_id: UUID
    cart_version: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    quote_digest: str = Field(strict=True, pattern="^[0-9a-f]{64}$")
    shipping: ShippingAddress = Field(repr=False)


class PurchaseLine(PurchaseModel):
    product_id: UUID
    sku: str
    name: str
    quantity: int
    unit_price_minor: int
    line_total_minor: int
    currency: str
    images: tuple[ProductImageReference, ...] = Field(default=(), max_length=8)


type AfterSaleState = Literal[
    "requested",
    "return_required",
    "return_in_transit",
    "refund_queued",
    "refund_processing",
    "refunded",
    "rejected",
    "withdrawn",
    "review",
]


class OrderAfterSale(PurchaseModel):
    """Current, non-private link to an order's most recent aftersale."""

    case_id: UUID
    status: AfterSaleState
    version: int = Field(strict=True, ge=1)
    created_at: datetime
    cancelled_before_dispatch: bool = False


class PurchaseOrder(PurchaseModel):
    order_id: UUID
    order_no: str
    status: Literal[
        "pending_payment",
        "paid",
        "processing",
        "shipped",
        "delivered",
        "cancelled",
        "refund_pending",
        "refunded",
    ]
    currency: str
    total_amount_minor: int
    items: tuple[PurchaseLine, ...]
    shipping: ShippingAddress = Field(repr=False)
    created_at: datetime
    expires_at: datetime
    cancelled_reason: Literal["user", "expired"] | None
    aftersale: OrderAfterSale | None = None
    hidden_from_customer: bool = False
    cancellation_requested: bool = False


class CancelBeforeDispatchInput(PurchaseModel):
    client_request_id: UUID


class PurchaseOrderPage(PurchaseModel):
    items: tuple[PurchaseOrder, ...]
    has_more: bool
    next_cursor: str | None
    # Internal phases bind bounded agent pages to the original query bucket,
    # even when cancellation commits while the current order view is read.
    _queue_phases: dict[UUID, int] = PrivateAttr(default_factory=dict)

    def cursor_for(self, order: PurchaseOrder) -> str:
        phase = self._queue_phases.get(order.order_id)
        return f"{phase}:{order.order_id}" if phase is not None else str(order.order_id)


class ClosedOrderPreview(PurchaseModel):
    eligible_count: int = Field(ge=0, strict=True)
    cutoff: AwareDatetime
    selection_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ClosedOrdersCleared(PurchaseModel):
    cleared_count: int = Field(ge=0, strict=True)
    order_ids: tuple[UUID, ...]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (len(self.order_ids) != self.cleared_count
                or len(set(self.order_ids)) != len(self.order_ids)):
            raise ValueError("Clear receipt count must match its unique order IDs")
        return self


@dataclass(frozen=True, slots=True)
class PurchaseScope:
    tenant_id: UUID
    customer_id: UUID
    subject: str


class PurchasingRepository(Protocol):
    async def inventory(self, scope: PurchaseScope, product_id: UUID) -> InventoryView: ...
    async def adjust(
        self, scope: PurchaseScope, product_id: UUID, input: InventoryAdjustment, trace_id: UUID
    ) -> InventoryView: ...
    async def inventory_events(
        self, scope: PurchaseScope, product_id: UUID
    ) -> tuple[InventoryEvent, ...]: ...
    async def cart(self, scope: PurchaseScope) -> CartView: ...
    async def change_cart(
        self, scope: PurchaseScope, input: CartChange, trace_id: UUID
    ) -> CartView: ...
    async def checkout(
        self, scope: PurchaseScope, input: CheckoutInput, trace_id: UUID
    ) -> PurchaseOrder: ...
    async def orders(
        self, scope: PurchaseScope, cursor: str | UUID | None = None
    ) -> PurchaseOrderPage: ...
    async def order(self, scope: PurchaseScope, order_id: UUID) -> PurchaseOrder: ...
    async def order_visibility(self, scope: PurchaseScope, order_id: UUID) -> PurchaseOrder: ...
    async def cancel(
        self, scope: PurchaseScope, order_id: UUID, trace_id: UUID
    ) -> PurchaseOrder: ...
    async def hide_order(self, scope: PurchaseScope, order_id: UUID) -> PurchaseOrder: ...
    async def closed_order_summary(self, scope: PurchaseScope) -> ClosedOrderPreview: ...
    async def clear_closed_orders(
        self, scope: PurchaseScope, preview: ClosedOrderPreview,
    ) -> ClosedOrdersCleared: ...
    async def expire(self) -> int: ...


def scope(actor: ActorContext) -> PurchaseScope:
    if actor.subject is None:
        raise PurchaseError("PURCHASE_FORBIDDEN")
    return PurchaseScope(actor.tenant_id, actor.customer_id, actor.subject)


class PurchasingService:
    def __init__(self, repository: PurchasingRepository) -> None:
        self.repository = repository

    @asynccontextmanager
    async def worker(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async def expire() -> bool:
            await self.repository.expire()
            return False

        async with managed_workers(
            BackgroundWorker.RESERVATION_EXPIRY, expire, telemetry=telemetry, interval=5
        ):
            yield
