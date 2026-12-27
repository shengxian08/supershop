"""Persist paid-order merchant notifications and per-account read receipts."""

import sqlalchemy as sa
from alembic import op

revision = "20261013_0040"
down_revision = "20261010_0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "merchant_order_notifications",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_merchant_notification_recent",
        "merchant_order_notifications",
        ["tenant_id", "occurred_at", "order_id"],
    )
    op.create_table(
        "merchant_notification_reads",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_customer_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_subject", sa.String(256), primary_key=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["merchant_order_notifications.tenant_id", "merchant_order_notifications.order_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "actor_customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="notification_subject"
        ),
    )
    # Recover missed orders from confirmed payment + consumed reservation, never
    # from an agent's answer, a callback hint, or an unverified legacy order status.
    op.execute("""
        INSERT INTO merchant_order_notifications (tenant_id, order_id, occurred_at)
        SELECT c.tenant_id, c.order_id, COALESCE(p.channel_paid_at, p.updated_at, c.created_at)
        FROM order_checkouts c JOIN payments p
          ON p.tenant_id=c.tenant_id AND p.order_id=c.order_id
        WHERE c.reservation_status='consumed' AND p.state='paid'
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.drop_table("merchant_notification_reads")
    op.drop_table("merchant_order_notifications")
