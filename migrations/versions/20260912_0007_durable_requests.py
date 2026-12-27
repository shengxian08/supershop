"""Persist bounded queue admission and an execution fencing token."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260912_0007"
down_revision: str | None = "20260912_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("durable_message", sa.Text(), nullable=True))
    op.add_column("agent_runs", sa.Column("claim_token", sa.Uuid(), nullable=True))
    op.create_check_constraint(
        "run_durable_message",
        "agent_runs",
        "durable_message IS NULL OR octet_length(durable_message) BETWEEN 1 AND 32000",
    )
    op.create_check_constraint(
        "run_claim", "agent_runs", "claim_token IS NULL OR durable_message IS NOT NULL"
    )
    op.create_index(
        "ix_agent_runs_queued",
        "agent_runs",
        ["created_at", "id"],
        postgresql_where=sa.text(
            "status = 'running' AND durable_message IS NOT NULL AND claim_token IS NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_agent_runs_queued", table_name="agent_runs")
    op.drop_constraint(op.f("ck_agent_runs_run_claim"), "agent_runs", type_="check")
    op.drop_constraint(op.f("ck_agent_runs_run_durable_message"), "agent_runs", type_="check")
    op.drop_column("agent_runs", "claim_token")
    op.drop_column("agent_runs", "durable_message")
