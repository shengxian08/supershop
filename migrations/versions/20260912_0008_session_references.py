"""Persist bounded identifier-only session references."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20260912_0008"
down_revision: str | None = "20260912_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agent_sessions",
        sa.Column(
            "session_references",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_check_constraint(
        "session_references_size",
        "agent_sessions",
        "jsonb_typeof(session_references) = 'object' "
            "AND octet_length(session_references::text) <= 4096",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_agent_sessions_session_references_size"), "agent_sessions", type_="check"
    )
    op.drop_column("agent_sessions", "session_references")
