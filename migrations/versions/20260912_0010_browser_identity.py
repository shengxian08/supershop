"""One-use browser login state and revocable, hashed browser sessions."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260912_0010"
down_revision: str | None = "20260912_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "browser_login_pending",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column("binding_hash", sa.String(64), nullable=False),
        sa.Column("nonce_hash", sa.String(64), nullable=False),
        sa.Column("code_verifier", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state_hash ~ '^[0-9a-f]{64}$'", name="login_state_hash"),
        sa.CheckConstraint("binding_hash ~ '^[0-9a-f]{64}$'", name="login_binding_hash"),
        sa.CheckConstraint("nonce_hash ~ '^[0-9a-f]{64}$'", name="login_nonce_hash"),
        sa.CheckConstraint("code_verifier ~ '^[A-Za-z0-9._~-]{43,128}$'", name="login_verifier"),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '5 minutes'",
            name="login_lifetime",
        ),
    )
    op.create_index(
        "ix_browser_login_pending_expiry", "browser_login_pending", ["expires_at", "state_hash"]
    )
    op.create_table(
        "identity_subject_bindings",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("issuer", sa.String(512), primary_key=True),
        sa.Column("actor_subject", sa.String(256), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_identity_binding_customer",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id", "issuer", "customer_id", name="uq_identity_binding_customer"
        ),
        sa.UniqueConstraint(
            "tenant_id", "issuer", "actor_subject", "customer_id", name="uq_identity_binding_actor"
        ),
        sa.CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="identity_subject"),
        sa.CheckConstraint("char_length(issuer) BETWEEN 1 AND 512", name="identity_issuer"),
    )
    op.create_table(
        "browser_sessions",
        sa.Column("session_hash", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("csrf_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "issuer", "actor_subject", "customer_id"],
            [
                "identity_subject_bindings.tenant_id",
                "identity_subject_bindings.issuer",
                "identity_subject_bindings.actor_subject",
                "identity_subject_bindings.customer_id",
            ],
            name="fk_browser_session_identity",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("session_hash ~ '^[0-9a-f]{64}$'", name="browser_session_hash"),
        sa.CheckConstraint("csrf_hash ~ '^[0-9a-f]{64}$'", name="browser_csrf_hash"),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '8 hours'",
            name="browser_lifetime",
        ),
        sa.CheckConstraint(
            "revoked_at IS NULL OR revoked_at >= created_at", name="browser_revoked"
        ),
    )
    op.create_index(
        "ix_browser_sessions_expiry", "browser_sessions", ["expires_at", "session_hash"]
    )
    op.create_index(
        "ix_browser_sessions_identity",
        "browser_sessions",
        ["tenant_id", "issuer", "actor_subject", "expires_at"],
    )


def downgrade() -> None:
    op.drop_table("browser_sessions")
    op.drop_table("identity_subject_bindings")
    op.drop_table("browser_login_pending")
