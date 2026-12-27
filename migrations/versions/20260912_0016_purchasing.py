"""Stock ledger, carts and atomic unpaid checkout reservations."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260912_0016"
down_revision: str | None = "20260912_0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "inventory",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("product_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("on_hand", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("reserved", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("version", sa.BigInteger(), primary_key=False, nullable=False),
        sa.CheckConstraint(
            "on_hand >= 0 AND on_hand <= 1000000000 AND reserved >= 0 AND reserved <= on_hand",
            name=op.f("ck_inventory_inventory_counters"),
        ),
        sa.CheckConstraint("version >= 0", name=op.f("ck_inventory_inventory_version")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name=op.f("fk_inventory_tenant_id_products"),
            ondelete="RESTRICT",
        ),
    )
    op.create_table(
        "inventory_events",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("product_id", sa.Uuid(), primary_key=False, nullable=False),
        sa.Column("customer_id", sa.Uuid(), primary_key=False, nullable=False),
        sa.Column("actor_subject", sa.String(length=256), primary_key=False, nullable=False),
        sa.Column("trace_id", sa.Uuid(), primary_key=False, nullable=False),
        sa.Column("operation", sa.String(length=16), primary_key=False, nullable=False),
        sa.Column("order_no", sa.String(length=64), primary_key=False, nullable=True),
        sa.Column("delta_on_hand", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("delta_reserved", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("on_hand", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("reserved", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("version", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("reason", sa.String(length=200), primary_key=False, nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.CheckConstraint(
            "on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand AND version > 0",
            name=op.f("ck_inventory_events_inventory_event_counters"),
        ),
        sa.CheckConstraint(
            "operation IN ('adjust','reserve','release')",
            name=op.f("ck_inventory_events_inventory_event_operation"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["inventory.tenant_id", "inventory.product_id"],
            name=op.f("fk_inventory_events_tenant_id_inventory"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id", "product_id", "version", name=op.f("uq_inventory_event_version")
        ),
    )
    op.create_index(
        "ix_inventory_events_product", "inventory_events", ["tenant_id", "product_id", "version"]
    )
    op.create_table(
        "purchase_carts",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("customer_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("actor_subject", sa.String(length=256), primary_key=True, nullable=False),
        sa.Column("version", sa.BigInteger(), primary_key=False, nullable=False),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256",
            name=op.f("ck_purchase_carts_cart_subject"),
        ),
        sa.CheckConstraint("version >= 0", name=op.f("ck_purchase_carts_cart_version")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_purchase_carts_tenant_id_customers"),
            ondelete="RESTRICT",
        ),
    )
    op.create_table(
        "purchase_cart_items",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("customer_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("actor_subject", sa.String(length=256), primary_key=True, nullable=False),
        sa.Column("product_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("quantity", sa.Integer(), primary_key=False, nullable=False),
        sa.CheckConstraint(
            "quantity BETWEEN 1 AND 99", name=op.f("ck_purchase_cart_items_cart_quantity")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name=op.f("fk_purchase_cart_items_tenant_id_products"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id", "actor_subject"],
            [
                "purchase_carts.tenant_id",
                "purchase_carts.customer_id",
                "purchase_carts.actor_subject",
            ],
            name=op.f("fk_purchase_cart_items_tenant_id_purchase_carts"),
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "purchase_receipts",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("customer_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("actor_subject", sa.String(length=256), primary_key=True, nullable=False),
        sa.Column("request_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("fingerprint", sa.String(length=64), primary_key=False, nullable=False),
        sa.Column("kind", sa.String(length=16), primary_key=False, nullable=False),
        sa.Column("result", JSONB(), primary_key=False, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.CheckConstraint(
            "fingerprint ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_purchase_receipts_purchase_receipt_fingerprint"),
        ),
        sa.CheckConstraint(
            "kind IN ('cart','checkout','inventory')",
            name=op.f("ck_purchase_receipts_purchase_receipt_kind"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(result) = 'object' AND pg_column_size(result) <= 131072",
            name=op.f("ck_purchase_receipts_purchase_receipt_result"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_purchase_receipts_tenant_id_customers"),
            ondelete="RESTRICT",
        ),
    )
    op.create_table(
        "order_checkouts",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("order_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("customer_id", sa.Uuid(), primary_key=False, nullable=False),
        sa.Column("actor_subject", sa.String(length=256), primary_key=False, nullable=False),
        sa.Column("trace_id", sa.Uuid(), primary_key=False, nullable=False),
        sa.Column("shipping", JSONB(), primary_key=False, nullable=False),
        sa.Column("items", JSONB(), primary_key=False, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column("reservation_status", sa.String(length=16), primary_key=False, nullable=False),
        sa.Column("cancelled_reason", sa.String(length=16), primary_key=False, nullable=True),
        sa.CheckConstraint(
            "cancelled_reason IS NULL OR cancelled_reason IN ('user','expired')",
            name=op.f("ck_order_checkouts_checkout_cancel_reason"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 50",
            name=op.f("ck_order_checkouts_checkout_items"),
        ),
        sa.CheckConstraint(
            "reservation_status IN ('held','released','consumed')",
            name=op.f("ck_order_checkouts_checkout_reservation_status"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(shipping) = 'object' AND pg_column_size(shipping) <= 8192",
            name=op.f("ck_order_checkouts_checkout_shipping"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_order_checkouts_tenant_id_customers"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["orders.tenant_id", "orders.id"],
            name=op.f("fk_order_checkouts_tenant_id_orders"),
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_checkout_expiry", "order_checkouts", ["reservation_status", "expires_at", "order_id"]
    )
    op.create_index(
        "ix_checkout_owner",
        "order_checkouts",
        ["tenant_id", "customer_id", "actor_subject", "created_at", "order_id"],
    )
    op.create_table(
        "stock_reservations",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("order_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("product_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("quantity", sa.Integer(), primary_key=False, nullable=False),
        sa.CheckConstraint(
            "quantity BETWEEN 1 AND 99", name=op.f("ck_stock_reservations_reservation_quantity")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["inventory.tenant_id", "inventory.product_id"],
            name=op.f("fk_stock_reservations_tenant_id_inventory"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["order_checkouts.tenant_id", "order_checkouts.order_id"],
            name=op.f("fk_stock_reservations_tenant_id_order_checkouts"),
            ondelete="RESTRICT",
        ),
    )


def downgrade() -> None:
    op.drop_table("stock_reservations")
    op.drop_table("order_checkouts")
    op.drop_table("purchase_receipts")
    op.drop_table("purchase_cart_items")
    op.drop_table("purchase_carts")
    op.drop_table("inventory_events")
    op.drop_table("inventory")
