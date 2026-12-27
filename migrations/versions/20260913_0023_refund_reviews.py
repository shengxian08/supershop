"""Durable merchant refund checks with one active operation per refund."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260913_0023"
down_revision: str | None = "20260913_0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "refund_rechecks",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("refund_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(length=256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("provider_key", sa.String(length=100), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("command_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("refund_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("refund_state", sa.String(length=16), nullable=True),
        sa.Column("observed_state", sa.String(length=16), nullable=True),
        sa.Column("failure_code", sa.String(length=40), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("attempts BETWEEN 0 AND 3", name="refund_recheck_attempts"),
        sa.CheckConstraint(
            "command_fingerprint ~ '^[0-9a-f]{64}$' AND "
            "request_fingerprint ~ '^[0-9a-f]{64}$' AND refund_fingerprint ~ '^[0-9a-f]{64}$'",
            name="refund_recheck_fingerprints",
        ),
        sa.CheckConstraint(
            "(status = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL)",
            name="refund_recheck_lease",
        ),
        sa.CheckConstraint(
            "(lease IS NULL) = (lease_until IS NULL)", name="refund_recheck_lease_pair"
        ),
        sa.CheckConstraint(
            "(status IN ('queued','running')) = (finished_at IS NULL) AND (status IN "
            "('queued','running')) = (outcome IS NULL)",
            name="refund_recheck_lifecycle",
        ),
        sa.CheckConstraint(
            "observed_state IS NULL OR observed_state IN "
            "('missing','processing','succeeded','closed','abnormal')",
            name="refund_recheck_observed_state",
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR (status = 'succeeded' AND outcome IN "
            "('refunded','unresolved','superseded')) OR (status = 'failed' AND outcome = "
            "'failed') OR (status = 'cancelled' AND outcome = 'cancelled')",
            name="refund_recheck_outcome",
        ),
        sa.CheckConstraint(
            "refund_state IS NULL OR refund_state IN ('queued','processing','succeeded','review')",
            name="refund_recheck_refund_state",
        ),
        sa.CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="refund_recheck_status",
        ),
        sa.CheckConstraint(
            "char_length(reason) BETWEEN 1 AND 200 AND char_length(actor_subject) BETWEEN 1 "
            "AND 256 AND char_length(provider_key) BETWEEN 1 AND 100",
            name="refund_recheck_text",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "refund_id"], ["refunds.tenant_id", "refunds.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_refund_recheck_request",
        ),
    )
    op.create_index(
        "ix_refund_recheck_due", "refund_rechecks", ["provider_key", "status", "created_at", "id"]
    )
    op.create_index(
        "ix_refund_recheck_refund",
        "refund_rechecks",
        ["tenant_id", "refund_id", "created_at", "id"],
    )
    op.create_index(
        "uq_refund_recheck_active",
        "refund_rechecks",
        ["tenant_id", "refund_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued','running')"),
    )


def downgrade() -> None:
    op.drop_table("refund_rechecks")
