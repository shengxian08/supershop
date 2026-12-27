"""Independent ordered image snapshots for working and published product content."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260912_0012"
down_revision: str | None = "20260912_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table, prefix in (("products", "product"), ("product_drafts", "draft")):
        op.add_column(
            table,
            sa.Column("images", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        )
        op.create_check_constraint(
            f"{prefix}_images",
            table,
            "jsonb_typeof(images) = 'array' AND jsonb_array_length(images) <= 8",
        )


def downgrade() -> None:
    for table, prefix in (("product_drafts", "draft"), ("products", "product")):
        op.drop_constraint(op.f(f"ck_{table}_{prefix}_images"), table, type_="check")
        op.drop_column(table, "images")
