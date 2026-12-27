"""Keep recent model limits after deleting conversation content."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260925_0032"
down_revision: str | None = "20260913_0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_run_usage_archive",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(256), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("charged_tokens", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "charged_tokens >= 0",
            name=op.f("ck_agent_run_usage_archive_archived_run_charged_tokens"),
        ),
    )
    op.create_index(
        "ix_agent_run_usage_archive_tenant_time", "agent_run_usage_archive",
        ["tenant_id", "started_at"],
    )
    op.create_index(
        "ix_agent_run_usage_archive_owner_time", "agent_run_usage_archive",
        ["tenant_id", "customer_id", "actor_subject", "started_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_agent_run_usage_archive_owner_time", table_name="agent_run_usage_archive")
    op.drop_index("ix_agent_run_usage_archive_tenant_time", table_name="agent_run_usage_archive")
    op.drop_table("agent_run_usage_archive")
