"""Durable channel operations and bounded webhook receipts."""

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
)
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class PaymentRow(Base):
    __tablename__ = "payments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", name="uq_payment_global_id"),
        UniqueConstraint("tenant_id", "order_id", name="uq_payment_order"),
        UniqueConstraint(
            "tenant_id", "customer_id", "actor_subject", "request_id", name="uq_payment_request"
        ),
        UniqueConstraint("provider_key", "transaction_id", name="uq_payment_transaction"),
        CheckConstraint(
            "state IN ('creating','open','processing','paid','expired','review')",
            name="payment_state",
        ),
        CheckConstraint(
            "amount_minor > 0 AND amount_minor <= 100000000 AND currency = 'CNY'",
            name="payment_amount",
        ),
        CheckConstraint("failures >= 0 AND attempts >= 0", name="payment_attempts"),
        Index("ix_payment_due", "provider_key", "state", "next_attempt_at", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    provider_key: Mapped[str] = mapped_column(String(100), nullable=False)
    channel_account_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    channel_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    description: Mapped[str] = mapped_column(String(127), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    code_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False)
    cancel_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    failures: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PaymentEventRow(Base):
    __tablename__ = "payment_events"
    __table_args__ = (
        ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="RESTRICT"),
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="payment_event_digest"),
        Index("ix_payment_event_payment", "payment_id"),
    )
    provider_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    payment_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
