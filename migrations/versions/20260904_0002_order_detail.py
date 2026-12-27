"""Add immutable order-detail snapshots."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260904_0002"
down_revision: str | None = "20260831_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("currency", sa.String(length=3), nullable=True))
    op.add_column("orders", sa.Column("total_amount_minor", sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        op.f("ck_orders_order_money"),
        "orders",
        "(currency IS NULL AND total_amount_minor IS NULL) OR "
        "(currency IS NOT NULL AND total_amount_minor IS NOT NULL AND "
        "currency ~ '^[A-Z]{3}$' AND total_amount_minor >= 0)",
    )
    op.create_table(
        "order_items",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("sku_snapshot", sa.String(length=64), nullable=False),
        sa.Column("product_name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price_minor", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("line_no > 0", name="order_item_line_no"),
        sa.CheckConstraint(
            "char_length(sku_snapshot) BETWEEN 1 AND 64",
            name="order_item_sku_snapshot",
        ),
        sa.CheckConstraint(
            "char_length(product_name_snapshot) BETWEEN 1 AND 200",
            name="order_item_product_name_snapshot",
        ),
        sa.CheckConstraint("quantity > 0", name="order_item_quantity"),
        sa.CheckConstraint("unit_price_minor >= 0", name="order_item_unit_price"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["orders.tenant_id", "orders.id"],
            name="fk_order_items_order",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "order_id", "line_no", name="pk_order_items"),
    )


def downgrade() -> None:
    op.drop_table("order_items")
    op.drop_constraint(op.f("ck_orders_order_money"), "orders", type_="check")
    op.drop_column("orders", "total_amount_minor")
    op.drop_column("orders", "currency")
