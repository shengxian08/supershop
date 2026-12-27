"""Private image metadata with leased file publication and immutable upload identity."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260912_0011"
down_revision: str | None = "20260912_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "image_assets",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("blob_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("media_type", sa.String(32), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_image_asset_customer",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_image_asset_request",
        ),
        sa.UniqueConstraint("tenant_id", "blob_id", name="uq_image_asset_blob"),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed')", name="image_asset_status"),
        sa.CheckConstraint(
            "source IN ('upload', 'generated', 'edited')", name="image_asset_source"
        ),
        sa.CheckConstraint(
            "media_type IN ('image/png', 'image/jpeg', 'image/webp')", name="image_asset_mime"
        ),
        sa.CheckConstraint("byte_size BETWEEN 1 AND 16777216", name="image_asset_bytes"),
        sa.CheckConstraint(
            "width > 0 AND height > 0 AND width::bigint * height <= 16000000",
            name="image_asset_pixels",
        ),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$' AND request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="image_asset_hashes",
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="image_asset_subject"
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND lease_expires_at IS NOT NULL AND ready_at IS NULL) OR "
            "(status = 'ready' AND lease_expires_at IS NULL AND ready_at IS NOT NULL) OR "
            "(status = 'failed' AND lease_expires_at IS NULL AND ready_at IS NULL)",
            name="image_asset_lifecycle",
        ),
    )
    op.create_index(
        "ix_image_assets_tenant_state", "image_assets", ["tenant_id", "status", "created_at", "id"]
    )
    op.create_index("ix_image_assets_lease", "image_assets", ["status", "lease_expires_at"])
    op.create_table(
        "image_asset_audit",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            ["image_assets.tenant_id", "image_assets.id"],
            name="fk_image_asset_audit_asset",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "asset_id", name="uq_image_asset_audit_upload"),
    )
    op.create_index(
        "ix_image_asset_audit_tenant_time", "image_asset_audit", ["tenant_id", "occurred_at", "id"]
    )

    op.create_table(
        "image_blob_attempts",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("blob_id", sa.Uuid(), primary_key=True),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            ["image_assets.tenant_id", "image_assets.id"],
            name="fk_image_blob_attempt_asset",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("byte_size BETWEEN 1 AND 16777216", name="image_blob_attempt_bytes"),
    )
    op.create_index(
        "ix_image_blob_attempt_cleanup",
        "image_blob_attempts",
        ["deleted_at", "created_at", "tenant_id", "blob_id"],
    )


def downgrade() -> None:
    op.drop_table("image_blob_attempts")
    op.drop_table("image_asset_audit")
    op.drop_table("image_assets")
