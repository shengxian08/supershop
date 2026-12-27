"""Explicit customer pre-dispatch cancellation policy and durable request receipts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261023_0048"
down_revision: str | None = "20261023_0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL statement_timeout = '15s'")
    op.add_column("aftersales", sa.Column(
        "cancelled_before_dispatch", sa.Boolean(), nullable=False, server_default=sa.false(),
    ))
    op.drop_constraint(op.f("ck_purchase_receipts_purchase_receipt_kind"),
                       "purchase_receipts", type_="check")
    op.create_check_constraint("purchase_receipt_kind", "purchase_receipts",
                               "kind IN ('cart','checkout','inventory','cancel')")


def downgrade() -> None:
    # Cancellation receipts are audit history: do not silently discard them on rollback.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL statement_timeout = '15s'")
    op.drop_constraint(op.f("ck_purchase_receipts_purchase_receipt_kind"),
                       "purchase_receipts", type_="check")
    op.create_check_constraint("purchase_receipt_kind", "purchase_receipts",
                               "kind IN ('cart','checkout','inventory')")
    op.drop_column("aftersales", "cancelled_before_dispatch")
