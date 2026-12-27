"""Local account credentials, one-use operator tokens and shared rate limits."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261021_0044"
down_revision: str | None = "20261014_0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "account_users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("username", sa.String(32), nullable=False),
        sa.Column("password_hash", sa.String(512), nullable=False),
        sa.Column("disabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_account_user_customer",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "username", name="uq_account_user_username"),
        sa.UniqueConstraint("tenant_id", "customer_id", name="uq_account_user_customer"),
        sa.UniqueConstraint("tenant_id", "actor_subject", name="uq_account_user_subject"),
        sa.CheckConstraint("username ~ '^[a-z][a-z0-9_-]{2,31}$'", name="account_username"),
        sa.CheckConstraint("password_hash LIKE '$argon2id$%'", name="account_password_hash"),
    )
    op.create_table(
        "account_tokens",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["account_id"], ["account_users.id"], ondelete="RESTRICT"),
        sa.CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="account_token_hash"),
        sa.CheckConstraint("kind IN ('invite','reset')", name="account_token_kind"),
        sa.CheckConstraint("username ~ '^[a-z][a-z0-9_-]{2,31}$'", name="account_token_username"),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + "
            "CASE WHEN kind='invite' THEN interval '24 hours' ELSE interval '30 minutes' END",
            name="account_token_lifetime",
        ),
    )
    op.create_index("ix_account_tokens_expiry", "account_tokens", ["expires_at"])
    op.create_table(
        "account_rate_limits",
        sa.Column("bucket_hash", sa.String(64), primary_key=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("bucket_hash ~ '^[0-9a-f]{64}$'", name="account_rate_hash"),
        sa.CheckConstraint("attempts > 0", name="account_rate_attempts"),
    )
    op.create_index("ix_account_rate_limits_expiry", "account_rate_limits", ["expires_at"])


def downgrade() -> None:
    op.drop_table("account_rate_limits")
    op.drop_table("account_tokens")
    op.drop_table("account_users")
