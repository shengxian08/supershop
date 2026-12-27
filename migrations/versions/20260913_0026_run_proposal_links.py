"""Durable trusted run provenance, independent of retained conversational messages."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260913_0026"
down_revision: str | None = "20260913_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for kind in ("catalog", "image", "dispatch"):
        table = f"{kind}_proposals"
        op.add_column(table, sa.Column("source_run_id", sa.Uuid(), nullable=True))
        op.create_index(
            f"ix_{kind}_proposal_run",
            table,
            ["tenant_id", "customer_id", "actor_subject", "source_run_id", "created_at", "id"],
            postgresql_where=sa.text("source_run_id IS NOT NULL"),
        )


def downgrade() -> None:
    for kind in ("dispatch", "image", "catalog"):
        table = f"{kind}_proposals"
        op.drop_index(f"ix_{kind}_proposal_run", table_name=table)
        op.drop_column(table, "source_run_id")
