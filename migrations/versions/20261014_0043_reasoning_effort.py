"""Keep the optional reasoning gear in the immutable request input."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261014_0043"
down_revision: str | None = "20261014_0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("reasoning_effort", sa.String(16), nullable=True))
    op.create_check_constraint(
        "run_reasoning_effort", "agent_runs",
        "reasoning_effort IS NULL OR reasoning_effort IN ('low','medium','high','xhigh')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_agent_runs_run_reasoning_effort"), "agent_runs", type_="check")
    op.drop_column("agent_runs", "reasoning_effort")
