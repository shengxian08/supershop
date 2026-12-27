from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class FulfillmentActionRow(Base):
    __tablename__ = "fulfillment_actions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "actor_customer_id",
            "actor_subject",
            "request_id",
            name="uq_fulfillment_request",
        ),
        UniqueConstraint(
            "tenant_id", "order_id", "operation", name="uq_fulfillment_order_operation"
        ),
        CheckConstraint("operation IN ('dispatch','receive')", name="fulfillment_operation"),
        CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="fulfillment_fingerprint"),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="fulfillment_subject"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    shipment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
