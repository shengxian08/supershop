"""Immutable daily reports with scoped request receipts and independent leases."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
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


class ReconciliationRow(Base):
    __tablename__ = "trade_reconciliations"
    __table_args__ = (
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
            name="uq_trade_reconciliation_request",
        ),
        CheckConstraint(
            "state IN ('queued','running','succeeded','failed','cancelled')",
            name="trade_reconciliation_state",
        ),
        CheckConstraint(
            "(state = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL) "
            "AND (lease IS NULL) = (lease_until IS NULL)",
            name="trade_reconciliation_lease",
        ),
        CheckConstraint(
            "(state IN ('queued','running')) = (finished_at IS NULL) "
            "AND (state = 'succeeded') = (snapshot_at IS NOT NULL) "
            "AND (snapshot_at IS NULL) = (summary IS NULL)",
            name="trade_reconciliation_lifecycle",
        ),
        CheckConstraint("attempts BETWEEN 0 AND 3", name="trade_reconciliation_attempts"),
        CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$' AND char_length(reason) BETWEEN 1 AND 200",
            name="trade_reconciliation_input",
        ),
        Index(
            "uq_trade_reconciliation_active",
            "tenant_id",
            unique=True,
            postgresql_where=text("state IN ('queued','running')"),
        ),
        Index("ix_trade_reconciliation_day", "tenant_id", "bill_date", "created_at"),
        Index("ix_trade_report_created", "tenant_id", "created_at", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid)
    actor_subject: Mapped[str] = mapped_column(String(256))
    client_request_id: Mapped[UUID] = mapped_column(Uuid)
    trace_id: Mapped[UUID] = mapped_column(Uuid)
    provider_key: Mapped[str] = mapped_column(String(100))
    account_key: Mapped[str] = mapped_column(String(100))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(200))
    bill_date: Mapped[date] = mapped_column(Date)
    state: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer)
    lease: Mapped[UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sha256: Mapped[str | None] = mapped_column(String(64))
    channel_sha1: Mapped[str | None] = mapped_column(String(40))
    summary: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))


class ReconciliationEntryRow(Base):
    __tablename__ = "trade_reconciliation_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "reconciliation_id"],
            ["trade_reconciliations.tenant_id", "trade_reconciliations.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("ordinal BETWEEN 1 AND 40000", name="trade_reconciliation_ordinal"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    reconciliation_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    issue: Mapped[str] = mapped_column(String(32))
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB)
