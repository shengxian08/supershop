"""Persist bounded cart proposals with immutable execution results."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260913_0031"
down_revision: str | None = "20260913_0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cart_proposals",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("source_run_id", sa.Uuid(), nullable=True),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("execution_request_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("product_fingerprint", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("input_snapshot", JSONB(), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("result_snapshot", JSONB(none_as_null=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_cart_proposal_request",
        ),
        sa.UniqueConstraint(
            "tenant_id", "execution_request_id", name="uq_cart_proposal_execution"
        ),
        sa.CheckConstraint(
            "status IN ('pending','applied','rejected','expired','stale')",
            name="cart_proposal_status",
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (finished_at IS NULL)", name="cart_proposal_lifecycle"
        ),
        sa.CheckConstraint(
            "(status = 'applied') = (result_snapshot IS NOT NULL)", name="cart_proposal_result"
        ),
        sa.CheckConstraint(
            "digest ~ '^[0-9a-f]{64}$' AND request_fingerprint ~ '^[0-9a-f]{64}$' "
            "AND product_fingerprint ~ '^[0-9a-f]{64}$'",
            name="cart_proposal_digests",
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="cart_proposal_subject"
        ),
        sa.CheckConstraint("expires_at > created_at", name="cart_proposal_expiry"),
        sa.CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' "
            "AND jsonb_typeof(snapshot) = 'object' "
            "AND (result_snapshot IS NULL OR jsonb_typeof(result_snapshot) = 'object') "
            "AND octet_length(input_snapshot::text) + octet_length(snapshot::text) "
            "+ COALESCE(octet_length(result_snapshot::text), 0) <= 16384",
            name="cart_proposal_snapshots",
        ),
    )
    op.create_index(
        "ix_cart_proposals_owner",
        "cart_proposals",
        ["tenant_id", "customer_id", "actor_subject", "created_at", "id"],
    )


    op.create_index(
        "ix_cart_proposal_run", "cart_proposals",
        ["tenant_id", "customer_id", "actor_subject", "source_run_id", "created_at", "id"],
        postgresql_where=sa.text("source_run_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("cart_proposals")
