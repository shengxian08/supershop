"""Authenticated daily trade reports and nullable channel event facts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20260913_0024"
down_revision: str | None = "20260913_0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("channel_paid_at", sa.DateTime(timezone=True)))
    op.add_column("payments", sa.Column("channel_account_key", sa.String(100)))
    op.add_column("refunds", sa.Column("channel_accepted_at", sa.DateTime(timezone=True)))
    op.create_table(
        "trade_reconciliations",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        *[
            sa.Column(name, sa.Uuid(), nullable=False)
            for name in ("customer_id", "client_request_id", "trace_id")
        ],
        *[
            sa.Column(name, sa.String(length), nullable=False)
            for name, length in (
                ("actor_subject", 256),
                ("provider_key", 100),
                ("account_key", 100),
                ("request_fingerprint", 64),
                ("reason", 200),
                ("state", 16),
            )
        ],
        sa.Column("bill_date", sa.Date(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease", sa.Uuid()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        *[
            sa.Column(name, sa.DateTime(timezone=True))
            for name in ("lease_until", "started_at", "finished_at", "snapshot_at")
        ],
        sa.Column("failure_code", sa.String(40)),
        sa.Column("sha256", sa.String(64)),
        sa.Column("channel_sha1", sa.String(40)),
        sa.Column("summary", postgresql.JSONB(none_as_null=True)),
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
            name="uq_trade_reconciliation_request",
        ),
        sa.CheckConstraint(
            "state IN ('queued','running','succeeded','failed','cancelled')",
            name="trade_reconciliation_state",
        ),
        sa.CheckConstraint(
            "(state = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL) "
            "AND (lease IS NULL) = (lease_until IS NULL)",
            name="trade_reconciliation_lease",
        ),
        sa.CheckConstraint(
            "(state IN ('queued','running')) = (finished_at IS NULL) "
            "AND (state = 'succeeded') = (snapshot_at IS NOT NULL) "
            "AND (snapshot_at IS NULL) = (summary IS NULL)",
            name="trade_reconciliation_lifecycle",
        ),
        sa.CheckConstraint("attempts BETWEEN 0 AND 3", name="trade_reconciliation_attempts"),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$' AND char_length(reason) BETWEEN 1 AND 200",
            name="trade_reconciliation_input",
        ),
    )
    op.create_index(
        "uq_trade_reconciliation_active",
        "trade_reconciliations",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('queued','running')"),
    )
    op.create_index(
        "ix_trade_reconciliation_day",
        "trade_reconciliations",
        ["tenant_id", "bill_date", "created_at"],
    )
    op.create_table(
        "trade_reconciliation_entries",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("reconciliation_id", sa.Uuid(), primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True),
        sa.Column("issue", sa.String(32), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "reconciliation_id"],
            ["trade_reconciliations.tenant_id", "trade_reconciliations.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("ordinal BETWEEN 1 AND 40000", name="trade_reconciliation_ordinal"),
    )


def downgrade() -> None:
    op.drop_table("trade_reconciliation_entries")
    op.drop_table("trade_reconciliations")
    op.drop_column("refunds", "channel_accepted_at")
    op.drop_column("payments", "channel_account_key")
    op.drop_column("payments", "channel_paid_at")
