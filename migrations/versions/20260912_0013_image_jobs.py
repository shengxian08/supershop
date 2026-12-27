"""Durable, scoped image-model jobs with reserved output assets."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260912_0013"
down_revision: str | None = "20260912_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "image_jobs",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("input_snapshot", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("usage", JSONB(), nullable=True),
        sa.Column("provider_request_id", sa.String(512), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_image_job_customer",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            ["image_assets.tenant_id", "image_assets.id"],
            name="fk_image_job_output",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_image_job_request",
        ),
        sa.UniqueConstraint("tenant_id", "asset_id", name="uq_image_job_asset"),
        sa.CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled','interrupted')",
            name="image_job_status",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' AND pg_column_size(input_snapshot) <= 32768",
            name="image_job_input",
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="image_job_subject"
        ),
        sa.CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="image_job_fingerprint"),
        sa.CheckConstraint(
            "(status = 'queued' AND started_at IS NULL "
            "AND lease_expires_at IS NULL AND finished_at IS NULL) OR "
            "(status = 'running' AND started_at IS NOT NULL "
            "AND lease_expires_at IS NOT NULL AND finished_at IS NULL) OR "
            "(status IN ('succeeded','failed','cancelled','interrupted') "
            "AND lease_expires_at IS NULL AND finished_at IS NOT NULL)",
            name="image_job_lifecycle",
        ),
    )
    op.create_index(
        "ix_image_jobs_queue", "image_jobs", ["status", "created_at", "tenant_id", "id"]
    )
    op.create_index(
        "ix_image_jobs_owner",
        "image_jobs",
        ["tenant_id", "customer_id", "actor_subject", "created_at", "id"],
    )
    op.create_index("ix_image_jobs_lease", "image_jobs", ["status", "lease_expires_at"])


def downgrade() -> None:
    op.drop_table("image_jobs")
