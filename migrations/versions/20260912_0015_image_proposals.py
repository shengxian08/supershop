"""Image approvals bind immutable inputs before atomic durable queue admission."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260912_0015"
down_revision: str | None = "20260912_0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "image_proposals",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("execution_request_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("input_snapshot", JSONB(), nullable=False),
        sa.Column("reference_snapshot", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_image_proposal_customer",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "job_id"],
            ["image_jobs.tenant_id", "image_jobs.id"],
            name="fk_image_proposal_job",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_image_proposal_request",
        ),
        sa.UniqueConstraint(
            "tenant_id", "execution_request_id", name="uq_image_proposal_execution"
        ),
        sa.CheckConstraint(
            "status IN ('pending','accepted','rejected','expired','stale')",
            name="image_proposal_status",
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (finished_at IS NULL)", name="image_proposal_lifecycle"
        ),
        sa.CheckConstraint(
            "(status = 'accepted') = (job_id IS NOT NULL)", name="image_proposal_result"
        ),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="image_proposal_digest"),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'", name="image_proposal_fingerprint"
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="image_proposal_subject"
        ),
        sa.CheckConstraint("char_length(model) BETWEEN 1 AND 256", name="image_proposal_model"),
        sa.CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' AND pg_column_size(input_snapshot) <= 32768",
            name="image_proposal_input",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(reference_snapshot) = 'array' "
            "AND jsonb_array_length(reference_snapshot) <= 4",
            name="image_proposal_references",
        ),
    )
    op.create_index(
        "ix_image_proposals_owner",
        "image_proposals",
        ["tenant_id", "customer_id", "actor_subject", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_table("image_proposals")
