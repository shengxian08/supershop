"""Persist bounded page hints and verified workflow progress on existing agent runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261014_0042"
down_revision = "20261013_0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("ui_context", postgresql.JSONB(), nullable=True))
    op.add_column("agent_runs", sa.Column("workflow_plan", postgresql.JSONB(), nullable=True))
    op.create_check_constraint(
        "run_ui_context_bytes", "agent_runs",
        "ui_context IS NULL OR octet_length(ui_context::text) <= 8192",
    )
    op.create_check_constraint(
        "run_workflow_plan_bytes", "agent_runs",
        "workflow_plan IS NULL OR octet_length(workflow_plan::text) <= 32768",
    )


def downgrade() -> None:
    op.drop_constraint("run_workflow_plan_bytes", "agent_runs", type_="check")
    op.drop_constraint("run_ui_context_bytes", "agent_runs", type_="check")
    op.drop_column("agent_runs", "workflow_plan")
    op.drop_column("agent_runs", "ui_context")
