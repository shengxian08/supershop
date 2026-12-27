"""Keep reply style separate from the durable business instruction."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261001_0034"
down_revision: str | None = "20260926_0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("response_mode", sa.String(16), nullable=True))
    op.create_check_constraint(
        "run_response_mode", "agent_runs",
        "response_mode IS NULL OR response_mode IN ('detailed','concise')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_agent_runs_run_response_mode"), "agent_runs", type_="check")
    op.drop_column("agent_runs", "response_mode")
