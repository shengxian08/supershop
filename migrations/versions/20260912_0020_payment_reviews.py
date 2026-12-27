"""Durable merchant payment checks with one active operation per payment."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260912_0020"
down_revision: str | None = "20260912_0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "payment_rechecks",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(length=256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("provider_key", sa.String(length=100), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("payment_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("payment_state", sa.String(length=16), nullable=True),
        sa.Column("observed_state", sa.String(length=16), nullable=True),
        sa.Column("failure_code", sa.String(length=40), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("attempts BETWEEN 0 AND 3", name="payment_recheck_attempts"),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$' AND payment_fingerprint ~ '^[0-9a-f]{64}$'",
            name="payment_recheck_fingerprints",
        ),
        sa.CheckConstraint(
            "(status = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL)",
            name="payment_recheck_lease",
        ),
        sa.CheckConstraint(
            "(lease IS NULL) = (lease_until IS NULL)", name="payment_recheck_lease_pair"
        ),
        sa.CheckConstraint(
            "(status IN ('queued','running')) = (finished_at IS NULL) AND (status IN "
            "('queued','running')) = (outcome IS NULL)",
            name="payment_recheck_lifecycle",
        ),
        sa.CheckConstraint(
            "observed_state IS NULL OR observed_state IN "
            "('missing','open','processing','paid','closed','review')",
            name="payment_recheck_observed_state",
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR (status = 'succeeded' AND outcome IN "
            "('paid','closed','unresolved','superseded')) OR (status = 'failed' AND outcome = "
            "'failed') OR (status = 'cancelled' AND outcome = 'cancelled')",
            name="payment_recheck_outcome",
        ),
        sa.CheckConstraint(
            "payment_state IS NULL OR payment_state IN "
            "('creating','open','processing','paid','expired','review')",
            name="payment_recheck_payment_state",
        ),
        sa.CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="payment_recheck_status",
        ),
        sa.CheckConstraint(
            "char_length(reason) BETWEEN 1 AND 200 AND char_length(actor_subject) BETWEEN 1 "
            "AND 256 AND char_length(provider_key) BETWEEN 1 AND 100",
            name="payment_recheck_text",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payment_id"], ["payments.tenant_id", "payments.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_payment_recheck_request",
        ),
    )
    op.create_index(
        "ix_payment_recheck_due", "payment_rechecks", ["provider_key", "status", "created_at", "id"]
    )
    op.create_index(
        "ix_payment_recheck_payment",
        "payment_rechecks",
        ["tenant_id", "payment_id", "created_at", "id"],
    )
    op.create_index(
        "uq_payment_recheck_active",
        "payment_rechecks",
        ["tenant_id", "payment_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued','running')"),
    )


def downgrade() -> None:
    op.drop_table("payment_rechecks")
