"""Bounded authenticated event inbox; never stores callback plaintext."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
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


class RefundNotificationRow(Base):
    __tablename__ = "refund_notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "refund_id"],
            ["refunds.tenant_id", "refunds.id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("provider_key", "event_id", name="uq_refund_notification_event"),
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="refund_notification_digest"),
        CheckConstraint(
            "state IN ('pending','done','failed') AND hint IN ('succeeded','closed','abnormal')",
            name="refund_notification_state",
        ),
        CheckConstraint(
            "(lease IS NULL) = (lease_until IS NULL) AND attempts BETWEEN 0 AND 3",
            name="refund_notification_lease",
        ),
        Index("ix_refund_notification_due", "provider_key", "state", "next_attempt_at", "id"),
        Index("ix_refund_notification_refund", "tenant_id", "refund_id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    refund_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    provider_key: Mapped[str] = mapped_column(String(100), nullable=False)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    hint: Mapped[str] = mapped_column(String(16), nullable=False)
    channel_refund_id: Mapped[str] = mapped_column(String(80), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(40))
    lease: Mapped[UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
