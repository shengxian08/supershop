"""Preserve the account schema installed by migration 0044 in shared metadata."""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Table,
    UniqueConstraint,
    Uuid,
)

from ecommerce_agent.infrastructure.database.models import Base

account_users = Table(
    "account_users",
    Base.metadata,
    Column("id", Uuid(), primary_key=True),
    Column("tenant_id", Uuid(), nullable=False),
    Column("customer_id", Uuid(), nullable=False),
    Column("actor_subject", String(256), nullable=False),
    Column("username", String(32), nullable=False),
    Column("password_hash", String(512), nullable=False),
    Column("disabled", Boolean(), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "customer_id"],
        ["customers.tenant_id", "customers.id"],
        name="fk_account_user_customer",
        ondelete="RESTRICT",
    ),
    UniqueConstraint("tenant_id", "username", name="uq_account_user_username"),
    UniqueConstraint("tenant_id", "customer_id", name="uq_account_user_customer"),
    UniqueConstraint("tenant_id", "actor_subject", name="uq_account_user_subject"),
    CheckConstraint("username ~ '^[a-z][a-z0-9_-]{2,31}$'", name="account_username"),
    CheckConstraint("password_hash LIKE '$argon2id$%'", name="account_password_hash"),
)

account_tokens = Table(
    "account_tokens",
    Base.metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("tenant_id", Uuid(), nullable=False),
    Column("username", String(32), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("account_id", Uuid(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT"),
    ForeignKeyConstraint(["account_id"], ["account_users.id"], ondelete="RESTRICT"),
    CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="account_token_hash"),
    CheckConstraint("kind IN ('invite','reset')", name="account_token_kind"),
    CheckConstraint("username ~ '^[a-z][a-z0-9_-]{2,31}$'", name="account_token_username"),
    CheckConstraint(
        "expires_at > created_at AND expires_at <= created_at + "
        "CASE WHEN kind='invite' THEN interval '24 hours' ELSE interval '30 minutes' END",
        name="account_token_lifetime",
    ),
    Index("ix_account_tokens_expiry", "expires_at"),
)

account_rate_limits = Table(
    "account_rate_limits",
    Base.metadata,
    Column("bucket_hash", String(64), primary_key=True),
    Column("attempts", Integer(), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("bucket_hash ~ '^[0-9a-f]{64}$'", name="account_rate_hash"),
    CheckConstraint("attempts > 0", name="account_rate_attempts"),
    Index("ix_account_rate_limits_expiry", "expires_at"),
)
