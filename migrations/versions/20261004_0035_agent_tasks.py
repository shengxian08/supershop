"""Persist task identity; legacy rows retain their original replay behavior."""

import sqlalchemy as sa
from alembic import op

revision = "20261004_0035"
down_revision = "20261001_0034"
branch_labels = None
depends_on = None
TERMINAL = (
    "(status = 'running' AND completed_at IS NULL AND failure_cat"
    "egory IS NULL AND retryable = false) OR (status = 'succeeded"
    "' AND completed_at IS NOT NULL AND failure_category IS NULL "
    "AND model_step_count >= 1 AND retryable = false) OR (status "
    "= 'failed' AND completed_at IS NOT NULL AND failure_category"
    " IS NOT NULL AND failure_category IN ('RUN_TIMEOUT', 'MODEL_"
    "TIMEOUT', 'MODEL_PROVIDER_FAILED', 'MAX_STEPS_EXCEEDED', 'MA"
    "X_TOOL_CALLS_EXCEEDED', 'DUPLICATE_TOOL_CALL_ID', 'DUPLICATE"
    "_TOOL_CALL', 'INVALID_MODEL_RESPONSE', 'MODEL_ANSWER_TOO_LAR"
    "GE', 'TASK_ACCESS_DENIED', 'INTERNAL_ERROR')) OR (status = '"
    "interrupted' AND completed_at IS NOT NULL AND failure_catego"
    "ry IS NOT NULL AND failure_category = 'INTERRUPTED')"
)


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("task_mode", sa.String(20), nullable=True))
    op.create_check_constraint(
        "run_task_mode",
        "agent_runs",
        "task_mode IS NULL OR task_mode IN ('shopping','merchant_ops','aftersales')",
    )
    op.drop_constraint(op.f("ck_agent_runs_run_terminal_state"), "agent_runs", type_="check")
    op.create_check_constraint("run_terminal_state", "agent_runs", TERMINAL)


def downgrade() -> None:
    op.execute(
        
            "UPDATE agent_runs SET failure_category='INTERNAL_ERROR' WHER"
            "E failure_category='TASK_ACCESS_DENIED'"
        
    )
    op.drop_constraint(op.f("ck_agent_runs_run_terminal_state"), "agent_runs", type_="check")
    op.create_check_constraint(
        "run_terminal_state", "agent_runs", TERMINAL.replace("'TASK_ACCESS_DENIED', ", "")
    )
    op.drop_constraint(op.f("ck_agent_runs_run_task_mode"), "agent_runs", type_="check")
    op.drop_column("agent_runs", "task_mode")
