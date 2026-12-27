from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class OrderStatus(StrEnum):
    REFUND_PENDING = "refund_pending"
    REFUNDED = "refunded"
    PENDING_PAYMENT = "pending_payment"
    PAID = "paid"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class ShipmentStatus(StrEnum):
    LABEL_CREATED = "label_created"
    IN_TRANSIT = "in_transit"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    EXCEPTION = "exception"


@dataclass(frozen=True, slots=True)
class ShipmentEventView:
    description: str
    occurred_at: datetime
    location: str | None = None


@dataclass(frozen=True, slots=True)
class ShipmentView:
    carrier: str
    tracking_number: str
    status: ShipmentStatus
    latest_event: ShipmentEventView | None = None
    estimated_delivery_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OrderStatusView:
    order_no: str
    status: OrderStatus
    shipment: ShipmentView | None


@dataclass(frozen=True, slots=True)
class OrderItemView:
    line_no: int
    sku_snapshot: str
    product_name_snapshot: str
    quantity: int
    unit_price_minor: int


@dataclass(frozen=True, slots=True)
class OrderView:
    order_no: str
    status: OrderStatus
    created_at: datetime
    currency: str | None
    total_amount_minor: int | None
    items: tuple[OrderItemView, ...]
    items_has_more: bool
