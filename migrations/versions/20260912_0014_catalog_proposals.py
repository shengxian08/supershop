"""Scoped immutable proposed commands and atomic confirmation results."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260912_0014"
down_revision: str | None = "20260912_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "catalog_proposals",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("execution_request_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("input_snapshot", JSONB(), nullable=False),
        sa.Column("before_snapshot", JSONB(), nullable=True),
        sa.Column("published_snapshot", JSONB(), nullable=True),
        sa.Column("result_snapshot", JSONB(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_proposal_customer",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_proposal_request",
        ),
        sa.UniqueConstraint("tenant_id", "execution_request_id", name="uq_proposal_execution"),
        sa.CheckConstraint(
            "status IN ('pending','applied','rejected','expired','stale')", name="proposal_status"
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (finished_at IS NULL)", name="proposal_lifecycle"
        ),
        sa.CheckConstraint(
            "(status = 'applied') = (result_snapshot IS NOT NULL)", name="proposal_result"
        ),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="proposal_digest"),
        sa.CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="proposal_fingerprint"),
        sa.CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="proposal_subject"),
        sa.CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' AND pg_column_size(input_snapshot) <= 32768",
            name="proposal_input",
        ),
    )
    op.create_index(
        "ix_proposals_owner",
        "catalog_proposals",
        ["tenant_id", "customer_id", "actor_subject", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_table("catalog_proposals")
