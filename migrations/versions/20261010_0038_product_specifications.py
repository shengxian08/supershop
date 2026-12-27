"""Store bounded published specifications without inferring facts for legacy products."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20261010_0038"
down_revision: str | None = "20261004_0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column("specifications", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_check_constraint(
        "product_specifications",
        "products",
        "jsonb_typeof(specifications) = 'object' "
        "AND octet_length(specifications::text) <= 2048",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_products_product_specifications"), "products", type_="check")
    op.drop_column("products", "specifications")
