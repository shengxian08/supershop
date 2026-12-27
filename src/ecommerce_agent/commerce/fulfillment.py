"""Merchant dispatch and customer receipt; carrier events remain a separate source."""

import unicodedata
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, field_validator

from ecommerce_agent.commerce.purchasing import (
    PurchaseLine,
    PurchaseModel,
    PurchaseOrder,
    PurchaseScope,
    scope,
)
from ecommerce_agent.security.actor import ActorContext


class DispatchInput(PurchaseModel):
    client_request_id: UUID
    carrier: str = Field(strict=True, min_length=1, max_length=100)
    tracking_number: str = Field(strict=True, pattern=r"^[A-Za-z0-9-]{1,100}$")

    @field_validator("carrier")
    @classmethod
    def text(cls, value: str) -> str:
        if not value.strip() or any(unicodedata.category(c).startswith("C") for c in value):
            raise ValueError("Invalid carrier")
        return value.strip()


class ReceiveInput(PurchaseModel):
    client_request_id: UUID
    shipment_id: UUID


class FulfillmentShipment(PurchaseModel):
    shipment_id: UUID
    carrier: str
    tracking_number: str
    status: Literal["label_created", "delivered"]
    source: Literal["merchant_recorded", "customer_confirmed"]
    created_at: datetime
    updated_at: datetime


class FulfillmentEvent(PurchaseModel):
    operation: Literal["dispatch", "receive"]
    occurred_at: datetime


class FulfillmentView(PurchaseModel):
    order_id: UUID
    shipment: FulfillmentShipment | None
    events: tuple[FulfillmentEvent, ...] = Field(max_length=2)


class MerchantOrderSummary(PurchaseModel):
    order_id: UUID
    order_no: str
    status: Literal["paid", "processing", "shipped", "delivered", "refund_pending", "refunded"]
    currency: str
    total_amount_minor: int
    created_at: datetime
    items: tuple[PurchaseLine, ...] = Field(default=(), max_length=50)


class MerchantNotification(PurchaseModel):
    notification_id: UUID
    kind: Literal["order_paid"] = "order_paid"
    occurred_at: datetime
    read_at: datetime | None
    order: MerchantOrderSummary


class MerchantNotificationPage(PurchaseModel):
    items: tuple[MerchantNotification, ...] = Field(max_length=20)
    unread_count: int = Field(ge=0)
    pending_dispatch_count: int = Field(ge=0)
    has_more: bool
    next_cursor: str | None


class MerchantOrderPage(PurchaseModel):
    items: tuple[MerchantOrderSummary, ...]
    has_more: bool
    next_cursor: str | None


class MerchantOrderDetail(PurchaseModel):
    order: PurchaseOrder = Field(repr=False)
    fulfillment: FulfillmentView


class ManagedOrderItem(PurchaseModel):
    product_id: UUID
    sku: str
    name: str
    quantity: int
    unit_price_minor: int
    line_total_minor: int
    currency: str


class ManagedOrderShipment(PurchaseModel):
    status: Literal["label_created", "in_transit", "out_for_delivery", "delivered", "exception"]
    carrier: str
    tracking_number: str


class ManagedOrderFacts(PurchaseModel):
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
    currency: str | None
    total_amount_minor: int | None
    items: tuple[ManagedOrderItem, ...] = Field(max_length=20)
    items_has_more: bool
    shipment: ManagedOrderShipment | None


class FulfillmentRepository(Protocol):
    async def lookup(
        self,
        who: PurchaseScope,
        *,
        order_id: UUID | None = None,
        order_no: str | None = None,
    ) -> ManagedOrderFacts: ...
    async def orders(
        self,
        who: PurchaseScope,
        cursor: str | None = None,
        *,
        dispatchable_only: bool = False,
    ) -> MerchantOrderPage: ...
    async def detail(self, who: PurchaseScope, order_id: UUID) -> MerchantOrderDetail: ...
    async def dispatch(
        self, who: PurchaseScope, order_id: UUID, body: DispatchInput, trace_id: UUID
    ) -> FulfillmentView: ...
    async def get(self, who: PurchaseScope, order_id: UUID) -> FulfillmentView: ...
    async def receive(
        self, who: PurchaseScope, order_id: UUID, body: ReceiveInput, trace_id: UUID
    ) -> FulfillmentView: ...
    async def notifications(
        self,
        who: PurchaseScope,
        cursor: str | None = None,
    ) -> MerchantNotificationPage: ...
    async def read_notification(
        self,
        who: PurchaseScope,
        notification_id: UUID,
    ) -> MerchantNotification: ...


class FulfillmentService:
    def __init__(self, repository: FulfillmentRepository) -> None:
        self.repository = repository

    async def managed_order(
        self,
        actor: ActorContext,
        *,
        order_id: UUID | None = None,
        order_no: str | None = None,
    ) -> ManagedOrderFacts:
        return await self.repository.lookup(scope(actor), order_id=order_id, order_no=order_no)
