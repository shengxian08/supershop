"""Inventory, cart and checkout records; legacy order projections stay independent."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class InventoryRow(Base):
    __tablename__ = "inventory"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"], ["products.tenant_id", "products.id"], ondelete="RESTRICT"
        ),
        CheckConstraint(
            "on_hand >= 0 AND on_hand <= 1000000000 AND reserved >= 0 AND reserved <= on_hand",
            name="inventory_counters",
        ),
        CheckConstraint("version >= 0", name="inventory_version"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    on_hand: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)


class InventoryEventRow(Base):
    __tablename__ = "inventory_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["inventory.tenant_id", "inventory.product_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "product_id", "version", name="uq_inventory_event_version"),
        CheckConstraint(
            "operation IN ('adjust','reserve','release','consume','return')",
            name="inventory_event_operation",
        ),
        CheckConstraint(
            "on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand AND version > 0",
            name="inventory_event_counters",
        ),
        Index("ix_inventory_events_product", "tenant_id", "product_id", "version"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    order_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delta_on_hand: Mapped[int] = mapped_column(BigInteger, nullable=False)
    delta_reserved: Mapped[int] = mapped_column(BigInteger, nullable=False)
    on_hand: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved: Mapped[int] = mapped_column(BigInteger, nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PurchaseCartRow(Base):
    __tablename__ = "purchase_carts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("version >= 0", name="cart_version"),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="cart_subject"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)


class PurchaseCartItemRow(Base):
    __tablename__ = "purchase_cart_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "actor_subject"],
            [
                "purchase_carts.tenant_id",
                "purchase_carts.customer_id",
                "purchase_carts.actor_subject",
            ],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "product_id"], ["products.tenant_id", "products.id"], ondelete="RESTRICT"
        ),
        CheckConstraint("quantity BETWEEN 1 AND 99", name="cart_quantity"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)


class PurchaseReceiptRow(Base):
    __tablename__ = "purchase_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "kind IN ('cart','checkout','inventory','cancel')", name="purchase_receipt_kind"
        ),
        CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="purchase_receipt_fingerprint"),
        CheckConstraint(
            "jsonb_typeof(result) = 'object' AND pg_column_size(result) <= 131072",
            name="purchase_receipt_result",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    result: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CheckoutRow(Base):
    __tablename__ = "order_checkouts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"], ["orders.tenant_id", "orders.id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "cancelled_reason IS NULL OR cancelled_reason IN ('user','expired')",
            name="checkout_cancel_reason",
        ),
        CheckConstraint(
            "reservation_status IN ('held','released','consumed')",
            name="checkout_reservation_status",
        ),
        CheckConstraint(
            "jsonb_typeof(shipping) = 'object' AND pg_column_size(shipping) <= 8192",
            name="checkout_shipping",
        ),
        CheckConstraint(
            "jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 50",
            name="checkout_items",
        ),
        Index(
            "ix_checkout_owner",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "created_at",
            "order_id",
        ),
        Index("ix_checkout_expiry", "reservation_status", "expires_at", "order_id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    shipping: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    items: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reservation_status: Mapped[str] = mapped_column(String(16), nullable=False)
    cancelled_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)


class CustomerHiddenOrderRow(Base):
    """Customer list visibility, independent from financial and order records."""

    __tablename__ = "customer_hidden_orders"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            name="fk_hidden_order_checkout", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"],
            name="fk_hidden_order_customer", ondelete="RESTRICT",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StockReservationRow(Base):
    __tablename__ = "stock_reservations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["inventory.tenant_id", "inventory.product_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("quantity BETWEEN 1 AND 99", name="reservation_quantity"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
