"""Add tenant-scoped catalog products."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260904_0003"
down_revision: str | None = "20260904_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "products",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sku", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=2000), nullable=False),
        sa.Column("price_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.CheckConstraint("char_length(sku) BETWEEN 1 AND 64", name="product_sku"),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="product_name"),
        sa.CheckConstraint(
            "char_length(description) BETWEEN 1 AND 2000", name="product_description"
        ),
        sa.CheckConstraint("price_minor >= 0", name="product_price"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="product_currency"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_products_tenant_id_tenants", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("tenant_id", "id", name="pk_products"),
        sa.UniqueConstraint("tenant_id", "sku", name="uq_products_tenant_sku"),
    )
    op.create_index(
        "ix_products_tenant_active_sku_id",
        "products",
        ["tenant_id", "is_active", "sku", "id"],
    )


def downgrade() -> None:
    op.drop_table("products")
