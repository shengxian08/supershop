"""Durable aftersales cases, immutable operation receipts and refund work."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class AfterSaleRow(Base):
    __tablename__ = "aftersales"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"], ["payments.tenant_id", "payments.id"], ondelete="RESTRICT"
        ),
        CheckConstraint(
            "status IN "
            "('requested','return_required','return_in_transit','refund_queued','refund_processing','refunded','rejected','withdrawn','review')",
            name="aftersale_status",
        ),
        CheckConstraint(
            "amount_minor BETWEEN 1 AND 100000000 AND currency = 'CNY' AND version >= 1",
            name="aftersale_amount_version",
        ),
        CheckConstraint(
            "char_length(reason) BETWEEN 1 AND 500 AND jsonb_typeof(items) = "
            "'array' AND jsonb_array_length(items) BETWEEN 1 AND 50",
            name="aftersale_snapshot",
        ),
        Index(
            "uq_aftersale_active",
            "tenant_id",
            "order_id",
            unique=True,
            postgresql_where=text("status NOT IN ('rejected','withdrawn')"),
        ),
        Index("ix_aftersale_owner", "tenant_id", "customer_id", "actor_subject", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    payment_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    order_no: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    items: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    return_required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    cancelled_before_dispatch: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    return_instructions: Mapped[str | None] = mapped_column(String(1000))
    carrier: Mapped[str | None] = mapped_column(String(100))
    tracking_no: Mapped[str | None] = mapped_column(String(100))
    merchant_note: Mapped[str | None] = mapped_column(String(500))
    restocked: Mapped[bool] = mapped_column(Boolean, nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RefundRow(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["aftersales.tenant_id", "aftersales.id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"], ["payments.tenant_id", "payments.id"], ondelete="RESTRICT"
        ),
        UniqueConstraint("id", name="uq_refund_global_id"),
        UniqueConstraint("tenant_id", "case_id", name="uq_refund_case"),
        UniqueConstraint("tenant_id", "payment_id", name="uq_refund_payment"),
        UniqueConstraint("provider_key", "channel_refund_id", name="uq_refund_channel"),
        CheckConstraint(
            "state IN ('queued','processing','succeeded','review')", name="refund_state"
        ),
        CheckConstraint(
            "refund_minor = total_minor AND total_minor BETWEEN 1 AND 100000000 "
            "AND currency = 'CNY'",
            name="refund_amount",
        ),
        CheckConstraint(
            "(lease IS NULL) = (lease_until IS NULL) AND attempts >= 0 AND failures >= 0",
            name="refund_lease",
        ),
        CheckConstraint(
            "char_length(transaction_id) BETWEEN 1 AND 80 AND "
            "char_length(provider_key) BETWEEN 1 AND 100",
            name="refund_binding",
        ),
        Index("ix_refund_due", "provider_key", "state", "next_attempt_at", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    order_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    payment_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    provider_key: Mapped[str] = mapped_column(String(100), nullable=False)
    transaction_id: Mapped[str] = mapped_column(String(80), nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    refund_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    notify_url: Mapped[str | None] = mapped_column(String(2048))
    approver_customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    approver_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    channel_refund_id: Mapped[str | None] = mapped_column(String(80))
    channel_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(40))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    failures: Mapped[int] = mapped_column(Integer, nullable=False)
    lease: Mapped[UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AfterSaleEventRow(Base):
    __tablename__ = "aftersale_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["aftersales.tenant_id", "aftersales.id"], ondelete="RESTRICT"
        ),
        CheckConstraint(
            "actor_role IN ('customer','merchant','system')", name="aftersale_event_role"
        ),
        Index("ix_aftersale_events", "tenant_id", "case_id", "occurred_at", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500))
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AfterSaleReceiptRow(Base):
    __tablename__ = "aftersale_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["aftersales.tenant_id", "aftersales.id"], ondelete="RESTRICT"
        ),
        CheckConstraint(
            "fingerprint ~ '^[0-9a-f]{64}$' AND jsonb_typeof(result) = 'object' "
            "AND pg_column_size(result) <= 131072",
            name="aftersale_receipt_result",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    merchant: Mapped[bool] = mapped_column(Boolean, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
