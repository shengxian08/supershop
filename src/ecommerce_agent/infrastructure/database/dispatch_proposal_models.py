"""Bounded immutable dispatch review snapshots and their atomic execution receipts."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class DispatchProposalRow(Base):
    __tablename__ = "dispatch_proposals"
    __table_args__ = (
        Index(
            "ix_dispatch_proposal_run",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "source_run_id",
            "created_at",
            "id",
            postgresql_where=text("source_run_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_dispatch_proposal_request",
        ),
        UniqueConstraint(
            "tenant_id", "execution_request_id", name="uq_dispatch_proposal_execution"
        ),
        CheckConstraint(
            "status IN ('pending','applied','rejected','expired','stale')",
            name="dispatch_proposal_status",
        ),
        CheckConstraint(
            "(status = 'pending') = (finished_at IS NULL)", name="dispatch_proposal_lifecycle"
        ),
        CheckConstraint(
            "(status = 'applied') = (result_snapshot IS NOT NULL)", name="dispatch_proposal_result"
        ),
        CheckConstraint(
            "digest ~ '^[0-9a-f]{64}$' AND request_fingerprint ~ '^[0-9a-f]{64}$' "
            "AND order_fingerprint ~ '^[0-9a-f]{64}$'",
            name="dispatch_proposal_digests",
        ),
        CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="dispatch_proposal_subject"
        ),
        CheckConstraint("expires_at > created_at", name="dispatch_proposal_expiry"),
        CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' "
            "AND jsonb_typeof(order_snapshot) = 'object' "
            "AND (result_snapshot IS NULL OR jsonb_typeof(result_snapshot) = 'object') "
            "AND octet_length(input_snapshot::text) + octet_length(order_snapshot::text) "
            "+ COALESCE(octet_length(result_snapshot::text), 0) <= 65536",
            name="dispatch_proposal_snapshots",
        ),
        Index(
            "ix_dispatch_proposals_owner",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "created_at",
            "id",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    order_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    source_run_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    client_request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    execution_request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    order_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    input_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    order_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    result_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
