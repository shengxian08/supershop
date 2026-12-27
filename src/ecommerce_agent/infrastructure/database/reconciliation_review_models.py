"""Append-only human findings linked to, but never replacing, bill facts."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class ReconciliationReviewCaseRow(Base):
    __tablename__ = "reconciliation_review_cases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "reconciliation_id", "ordinal"],
            [
                "trade_reconciliation_entries.tenant_id",
                "trade_reconciliation_entries.reconciliation_id",
                "trade_reconciliation_entries.ordinal",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "reconciliation_id", "ordinal", name="uq_bill_review_entry"),
        CheckConstraint("state IN ('in_progress','recorded')", name="bill_review_state"),
        CheckConstraint("version BETWEEN 1 AND 100", name="bill_review_version"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    reconciliation_id: Mapped[UUID] = mapped_column(Uuid)
    ordinal: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReconciliationReviewEventRow(Base):
    __tablename__ = "reconciliation_review_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            ["reconciliation_review_cases.tenant_id", "reconciliation_review_cases.id"],
            ondelete="CASCADE",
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
            name="uq_bill_review_request",
        ),
        CheckConstraint("version BETWEEN 1 AND 100", name="bill_review_event_version"),
        CheckConstraint("action IN ('begin','record','reopen','note')", name="bill_review_action"),
        CheckConstraint(
            "before_state IN ('unreviewed','in_progress','recorded') AND "
            "after_state IN ('in_progress','recorded')",
            name="bill_review_event_state",
        ),
        CheckConstraint(
            "char_length(note) BETWEEN 1 AND 500 AND request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="bill_review_input",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid)
    actor_subject: Mapped[str] = mapped_column(String(256))
    client_request_id: Mapped[UUID] = mapped_column(Uuid)
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    trace_id: Mapped[UUID] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(16))
    before_state: Mapped[str] = mapped_column(String(16))
    after_state: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
