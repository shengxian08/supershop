"""Add constrained published and draft product categories."""

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from alembic import op

revision: str = "20260926_0033"
down_revision: str | None = "20260925_0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EARPHONE_ID = UUID("e3000000-0000-4000-8000-000000000001")


def upgrade() -> None:
    for table, constraint in (
        ("products", "product_category"),
        ("product_drafts", "draft_category"),
    ):
        op.add_column(
            table, sa.Column("category", sa.String(16), nullable=False, server_default="other")
        )
        op.create_check_constraint(
            constraint, table, "category IN ('digital','home','daily','other')"
        )
    op.execute(
        sa.text("UPDATE products SET category = 'digital' WHERE id = :id")
        .bindparams(sa.bindparam("id", _EARPHONE_ID, type_=sa.Uuid()))
    )
    op.execute(
        sa.text("UPDATE product_drafts SET category = 'digital' WHERE product_id = :id")
        .bindparams(sa.bindparam("id", _EARPHONE_ID, type_=sa.Uuid()))
    )


def downgrade() -> None:
    for table, constraint in (
        ("product_drafts", "draft_category"),
        ("products", "product_category"),
    ):
        op.drop_constraint(op.f(f"ck_{table}_{constraint}"), table, type_="check")
        op.drop_column(table, "category")
