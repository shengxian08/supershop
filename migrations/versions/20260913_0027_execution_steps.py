"""Bounded owned execution steps; snapshots follow conversational retention."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260913_0027"
down_revision: str | None = "20260913_0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agent_runs",
        sa.Column("step_content_bytes", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        op.f("ck_agent_runs_run_step_content"),
        "agent_runs",
        "step_content_bytes BETWEEN 0 AND 262144",
    )
    # Frozen PostgreSQL DDL; no import of mutable application models at migration time.
    op.execute(
        sa.text("""
        CREATE TABLE agent_run_steps (
        tenant_id UUID NOT NULL,
        run_id UUID NOT NULL,
        sequence INTEGER NOT NULL,
        model_step INTEGER NOT NULL,
        kind VARCHAR(8) NOT NULL,
        tool_name VARCHAR(32),
        access VARCHAR(16) NOT NULL,
        status VARCHAR(16) NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE NOT NULL,
        completed_at TIMESTAMP WITH TIME ZONE,
        duration_ms INTEGER,
        error VARCHAR(32),
        display JSONB NOT NULL,
        content_bytes INTEGER NOT NULL,
        start_fingerprint VARCHAR(64) NOT NULL,
        finish_fingerprint VARCHAR(64),
        CONSTRAINT pk_agent_run_steps PRIMARY KEY (tenant_id, run_id, sequence),
        CONSTRAINT fk_agent_run_steps_tenant_id_agent_runs FOREIGN KEY(tenant_id, run_id)
        REFERENCES agent_runs (tenant_id, id) ON DELETE CASCADE,
        CONSTRAINT ck_agent_run_steps_step_counts CHECK (sequence BETWEEN 1 AND 2000 AND
        model_step BETWEEN 1 AND 1000),
        CONSTRAINT ck_agent_run_steps_step_sequence CHECK (kind IN ('model', 'tool') AND
        sequence = model_step * 2 - CASE WHEN kind='model' THEN 1 ELSE 0 END),
        CONSTRAINT ck_agent_run_steps_step_access CHECK (access IN ('customer', 'catalog',
        'manager')),
        CONSTRAINT ck_agent_run_steps_step_status CHECK (status IN ('running', 'succeeded',
        'failed')),
        CONSTRAINT ck_agent_run_steps_step_content CHECK (content_bytes BETWEEN 0 AND 16384 AND
        octet_length(display::text) <= 32768),
        CONSTRAINT ck_agent_run_steps_step_terminal CHECK ((status='running' AND completed_at IS
        NULL AND duration_ms IS NULL AND finish_fingerprint IS NULL AND error IS NULL) OR
        (status<>'running' AND completed_at >= started_at AND duration_ms BETWEEN 0 AND 86400000
        AND finish_fingerprint IS NOT NULL))
        )
    """)
    )


def downgrade() -> None:
    op.drop_table("agent_run_steps")
    op.drop_constraint(op.f("ck_agent_runs_run_step_content"), "agent_runs", type_="check")
    op.drop_column("agent_runs", "step_content_bytes")
