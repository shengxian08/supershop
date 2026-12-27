"""Keep specification edits private until the working revision is published."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20261023_0047"
down_revision: str | None = "20261022_0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL statement_timeout = '15s'")
    op.add_column(
        "product_drafts", sa.Column("specifications", JSONB(none_as_null=True), nullable=True)
    )
    op.create_check_constraint(
        "draft_specifications",
        "product_drafts",
        "specifications IS NULL OR (jsonb_typeof(specifications) = 'object' "
        "AND octet_length(specifications::text) <= 2048)",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_product_drafts_draft_specifications"), "product_drafts", type_="check"
    )
    op.drop_column("product_drafts", "specifications")
