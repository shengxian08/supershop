"""Add explicit catalog removal receipts; preserve all existing products and business rows."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261022_0046"
down_revision: str | None = "20261022_0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "catalog_product_deletions",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_subject", sa.String(256), primary_key=True),
        sa.Column("client_request_id", sa.Uuid(), primary_key=True),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("expected_version", sa.BigInteger(), nullable=False),
        sa.Column("product_version", sa.BigInteger(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("before_snapshot", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "product_id"], ["products.tenant_id", "products.id"],
                                name="fk_catalog_product_deletion_product", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"],
            name="fk_catalog_product_deletion_customer", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "product_id", name="uq_catalog_product_deletion_product"),
    )


def downgrade() -> None:
    op.drop_table("catalog_product_deletions")
