"""Persist customer-only order-list visibility without deleting business records."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261022_0045"
down_revision: str | None = "20261021_0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "customer_hidden_orders",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_subject", sa.String(256), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"], ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            name="fk_hidden_order_checkout", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"],
            name="fk_hidden_order_customer", ondelete="RESTRICT",
        ),
    )


def downgrade() -> None:
    op.drop_table("customer_hidden_orders")
