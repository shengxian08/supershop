"""Bounded execution progress, usage and resource reservations."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260912_0006"
down_revision: str | None = "20260912_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in (
        sa.Column("stage", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("progress_sequence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tool_name", sa.String(64), nullable=True),
        sa.Column(
            "cancel_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("usage", JSONB(), nullable=True),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("charged_tokens", sa.BigInteger(), nullable=False, server_default="0"),
    ):
        op.add_column("agent_runs", column)
    op.execute("UPDATE agent_runs SET stage=status WHERE status <> 'running'")
    op.create_check_constraint(
        "run_progress_safe",
        "agent_runs",
        "progress_sequence >= 0 AND stage IN "
        "('queued','model','tool','finalizing','cancelling','succeeded','failed','interrupted') "
        "AND (tool_name IS NULL OR tool_name IN "
        "('get_order','get_order_status','search_products','get_product_detail')) "
        "AND reserved_tokens >= 0 AND charged_tokens >= 0",
    )
    op.create_index("ix_agent_runs_admission", "agent_runs", ["tenant_id", "started_at"])


def downgrade() -> None:
    op.drop_index("ix_agent_runs_admission", table_name="agent_runs")
    op.drop_constraint(op.f("ck_agent_runs_run_progress_safe"), "agent_runs", type_="check")
    for name in (
        "charged_tokens",
        "reserved_tokens",
        "usage",
        "cancel_requested",
        "tool_name",
        "progress_sequence",
        "stage",
    ):
        op.drop_column("agent_runs", name)
