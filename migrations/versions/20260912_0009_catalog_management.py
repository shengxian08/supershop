"""Add editable catalog drafts, exact merchant grants and atomic mutation records."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20260912_0009"
down_revision: str | None = "20260912_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "products", sa.Column("version", sa.BigInteger(), nullable=False, server_default="1")
    )
    op.add_column("products", sa.Column("published_revision", sa.BigInteger(), nullable=True))
    for name in ("created_at", "updated_at"):
        op.add_column(
            "products",
            sa.Column(
                name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
            ),
        )
    op.add_column("products", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("product_version", "products", "version > 0")
    op.create_check_constraint(
        "product_published_revision",
        "products",
        "published_revision IS NULL OR published_revision > 0",
    )
    op.create_check_constraint(
        "product_archived", "products", "archived_at IS NULL OR is_active = false"
    )
    op.execute("UPDATE products SET published_revision = 1 WHERE is_active = true")
    op.create_index("ix_products_management_page", "products", ["tenant_id", "created_at", "id"])
    op.create_table(
        "product_drafts",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.String(2000), nullable=False),
        sa.Column("price_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name="fk_product_drafts_product",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "product_id", name="pk_product_drafts"),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="draft_name"),
        sa.CheckConstraint("char_length(description) BETWEEN 1 AND 2000", name="draft_description"),
        sa.CheckConstraint("price_minor >= 0", name="draft_price"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="draft_currency"),
        sa.CheckConstraint("revision > 0", name="draft_revision"),
    )
    op.execute(
        "INSERT INTO product_drafts "
        "(tenant_id, product_id, name, description, price_minor, currency, revision) "
        "SELECT tenant_id, id, name, description, price_minor, currency, 1 FROM products"
    )
    op.create_table(
        "catalog_memberships",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "customer_id", "actor_subject", name="pk_catalog_memberships"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_catalog_memberships_customer",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="membership_subject"
        ),
        sa.CheckConstraint("role IN ('catalog_editor','catalog_manager')", name="membership_role"),
    )
    op.create_table(
        "catalog_membership_events",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("tenant_id", "id", name="pk_catalog_membership_events"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_catalog_membership_events_customer",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="access_subject"),
        sa.CheckConstraint("role IN ('catalog_editor','catalog_manager')", name="access_role"),
        sa.CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="access_reason"),
    )
    op.create_table(
        "catalog_command_receipts",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(16), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("result_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="pk_catalog_command_receipts",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name="fk_catalog_receipts_product",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_catalog_receipts_customer",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="receipt_subject"),
        sa.CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="receipt_fingerprint"),
        sa.CheckConstraint(
            "operation IN ('create','update','publish','unpublish','archive')",
            name="receipt_operation",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(result_snapshot) = 'object' "
            "AND octet_length(result_snapshot::text) <= 32768",
            name="receipt_snapshot",
        ),
    )
    op.create_table(
        "product_audit_events",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(16), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("before_snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("after_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "id", name="pk_product_audit_events"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name="fk_product_audits_product",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "product_id", "version", name="uq_product_audits_version"),
        sa.CheckConstraint("version > 0", name="audit_version"),
        sa.CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="audit_subject"),
        sa.CheckConstraint(
            "operation IN ('create','update','publish','unpublish','archive')",
            name="audit_operation",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(after_snapshot) = 'object' "
            "AND octet_length(after_snapshot::text) <= 32768",
            name="audit_after",
        ),
        sa.CheckConstraint(
            "before_snapshot IS NULL OR (jsonb_typeof(before_snapshot) = 'object' "
            "AND octet_length(before_snapshot::text) <= 32768)",
            name="audit_before",
        ),
    )
    op.create_index(
        "ix_product_audits_product_version",
        "product_audit_events",
        ["tenant_id", "product_id", "version"],
    )
    op.create_index(
        "ix_product_audits_page",
        "product_audit_events",
        ["tenant_id", "product_id", "occurred_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_products_management_page", table_name="products")
    for table in (
        "product_audit_events",
        "catalog_command_receipts",
        "catalog_membership_events",
        "catalog_memberships",
        "product_drafts",
    ):
        op.drop_table(table)
    for name in ("product_version", "product_published_revision", "product_archived"):
        op.drop_constraint(op.f(f"ck_products_{name}"), "products", type_="check")
    for name in ("archived_at", "updated_at", "created_at", "published_revision", "version"):
        op.drop_column("products", name)
