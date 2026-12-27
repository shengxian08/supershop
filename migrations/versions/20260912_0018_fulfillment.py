"""Durable merchant dispatch and customer receipt audit."""

import sqlalchemy as sa
from alembic import op

revision = "20260912_0018"
down_revision = "20260912_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fulfillment_actions",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("shipment_id", sa.Uuid(), nullable=False),
        sa.Column("actor_customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("operation", sa.String(16), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_fulfillment_actions")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            name=op.f("fk_fulfillment_actions_tenant_id_order_checkouts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            name=op.f("fk_fulfillment_actions_tenant_id_shipments"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "actor_customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_fulfillment_actions_tenant_id_customers"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "actor_customer_id",
            "actor_subject",
            "request_id",
            name="uq_fulfillment_request",
        ),
        sa.UniqueConstraint(
            "tenant_id", "order_id", "operation", name="uq_fulfillment_order_operation"
        ),
        sa.CheckConstraint(
            "operation IN ('dispatch','receive')",
            name=op.f("ck_fulfillment_actions_fulfillment_operation"),
        ),
        sa.CheckConstraint(
            "fingerprint ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_fulfillment_actions_fulfillment_fingerprint"),
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256",
            name=op.f("ck_fulfillment_actions_fulfillment_subject"),
        ),
    )


def downgrade() -> None:
    op.drop_table("fulfillment_actions")
