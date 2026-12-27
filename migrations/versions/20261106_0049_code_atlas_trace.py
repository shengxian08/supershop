"""Bounded, owned application-call events for local Code Atlas live observation."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20261106_0049"
down_revision: str | None = "20261023_0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL statement_timeout = '15s'")
    op.create_table(
        "agent_code_trace",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"], ["agent_runs.tenant_id", "agent_runs.id"], ondelete="CASCADE"
        ),
        sa.CheckConstraint("sequence BETWEEN 1 AND 512", name="trace_sequence"),
        sa.CheckConstraint("octet_length(payload::text) <= 16384", name="trace_payload"),
    )


def downgrade() -> None:
    op.drop_table("agent_code_trace")
