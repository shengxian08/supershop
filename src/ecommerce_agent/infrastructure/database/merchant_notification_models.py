"""One durable paid-order event and independent read receipts for each merchant."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class MerchantOrderNotificationRow(Base):
    __tablename__ = "merchant_order_notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            ondelete="RESTRICT",
        ),
        Index("ix_merchant_notification_recent", "tenant_id", "occurred_at", "order_id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MerchantNotificationReadRow(Base):
    __tablename__ = "merchant_notification_reads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["merchant_order_notifications.tenant_id", "merchant_order_notifications.order_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="notification_subject"
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
