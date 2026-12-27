"""Human bill investigation cases and immutable request/event receipts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260913_0025"
down_revision: str | None = "20260913_0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reconciliation_review_cases",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("reconciliation_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "reconciliation_id", "ordinal"],
            [
                "trade_reconciliation_entries.tenant_id",
                "trade_reconciliation_entries.reconciliation_id",
                "trade_reconciliation_entries.ordinal",
            ],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "tenant_id", "reconciliation_id", "ordinal", name="uq_bill_review_entry"
        ),
        sa.CheckConstraint("state IN ('in_progress','recorded')", name="bill_review_state"),
        sa.CheckConstraint("version BETWEEN 1 AND 100", name="bill_review_version"),
    )
    op.create_table(
        "reconciliation_review_events",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("case_id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("before_state", sa.String(16), nullable=False),
        sa.Column("after_state", sa.String(16), nullable=False),
        sa.Column("note", sa.String(500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            ["reconciliation_review_cases.tenant_id", "reconciliation_review_cases.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_bill_review_request",
        ),
        sa.CheckConstraint("version BETWEEN 1 AND 100", name="bill_review_event_version"),
        sa.CheckConstraint(
            "action IN ('begin','record','reopen','note')", name="bill_review_action"
        ),
        sa.CheckConstraint(
            "before_state IN ('unreviewed','in_progress','recorded') AND "
            "after_state IN ('in_progress','recorded')",
            name="bill_review_event_state",
        ),
        sa.CheckConstraint(
            "char_length(note) BETWEEN 1 AND 500 AND request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="bill_review_input",
        ),
    )
    op.create_index(
        "ix_trade_report_created", "trade_reconciliations", ["tenant_id", "created_at", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_trade_report_created", table_name="trade_reconciliations")
    op.drop_table("reconciliation_review_events")
    op.drop_table("reconciliation_review_cases")
