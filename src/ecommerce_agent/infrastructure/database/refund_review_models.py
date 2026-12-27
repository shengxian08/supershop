"""Durable query-only operations, their initiator and bounded worker leases."""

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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class RefundRecheckRow(Base):
    __tablename__ = "refund_rechecks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "refund_id"], ["refunds.tenant_id", "refunds.id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_refund_recheck_request",
        ),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="refund_recheck_status",
        ),
        CheckConstraint(
            "(status IN ('queued','running')) = (finished_at IS NULL) AND (status IN "
            "('queued','running')) = (outcome IS NULL)",
            name="refund_recheck_lifecycle",
        ),
        CheckConstraint(
            "(status = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL)",
            name="refund_recheck_lease",
        ),
        CheckConstraint(
            "(lease IS NULL) = (lease_until IS NULL)", name="refund_recheck_lease_pair"
        ),
        CheckConstraint(
            "outcome IS NULL OR (status = 'succeeded' AND outcome IN "
            "('refunded','unresolved','superseded')) OR (status = 'failed' AND outcome = "
            "'failed') OR (status = 'cancelled' AND outcome = 'cancelled')",
            name="refund_recheck_outcome",
        ),
        CheckConstraint("attempts BETWEEN 0 AND 3", name="refund_recheck_attempts"),
        CheckConstraint(
            "char_length(reason) BETWEEN 1 AND 200 AND char_length(actor_subject) BETWEEN 1 "
            "AND 256 AND char_length(provider_key) BETWEEN 1 AND 100",
            name="refund_recheck_text",
        ),
        CheckConstraint(
            "command_fingerprint ~ '^[0-9a-f]{64}$' AND "
            "request_fingerprint ~ '^[0-9a-f]{64}$' AND refund_fingerprint ~ '^[0-9a-f]{64}$'",
            name="refund_recheck_fingerprints",
        ),
        CheckConstraint(
            "refund_state IS NULL OR refund_state IN ('queued','processing','succeeded','review')",
            name="refund_recheck_refund_state",
        ),
        CheckConstraint(
            "observed_state IS NULL OR observed_state IN "
            "('missing','processing','succeeded','closed','abnormal')",
            name="refund_recheck_observed_state",
        ),
        Index(
            "uq_refund_recheck_active",
            "tenant_id",
            "refund_id",
            unique=True,
            postgresql_where=text("status IN ('queued','running')"),
        ),
        Index("ix_refund_recheck_due", "provider_key", "status", "created_at", "id"),
        Index("ix_refund_recheck_refund", "tenant_id", "refund_id", "created_at", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    refund_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    client_request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    provider_key: Mapped[str] = mapped_column(String(100), nullable=False)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    command_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    refund_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    refund_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    observed_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    lease: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
