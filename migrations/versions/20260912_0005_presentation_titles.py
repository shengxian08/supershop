"""Persist safe display snapshots and first successful conversation titles."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20260912_0005"
down_revision: str | None = "20260904_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column("title", sa.String(41), nullable=True))
    op.add_column("conversation_turns", sa.Column("presentation", JSONB(), nullable=True))
    op.create_check_constraint(
        "turn_presentation_role",
        "conversation_turns",
        "presentation IS NULL OR (role = 'assistant' AND jsonb_typeof(presentation) = 'object')",
    )
    # Enumerate Python str.isspace() code points explicitly, independent of database locale.
    # SQL-only backfill works identically for online upgrades and Alembic --sql scripts.
    whitespace = (
        *range(9, 14),
        *range(28, 33),
        133,
        160,
        5760,
        *range(8192, 8203),
        8232,
        8233,
        8239,
        8287,
        12288,
    )
    characters = " || ".join(f"chr({code})" for code in whitespace)
    op.execute(
        sa.text(
            "WITH first_messages AS ("
            "SELECT DISTINCT ON (t.tenant_id, t.session_id) "
            "t.tenant_id, t.session_id, t.content FROM conversation_turns t "
            "JOIN agent_runs r ON r.tenant_id=t.tenant_id AND r.id=t.run_id "
            "AND r.session_id=t.session_id "
            "WHERE t.role='user' AND r.status='succeeded' "
            "ORDER BY t.tenant_id, t.session_id, t.sequence_no"
            "), normalized AS (SELECT tenant_id, session_id, "
            f"btrim(regexp_replace(translate(content, {characters}, "
            f"repeat(' ', {len(whitespace)})), ' +', ' ', 'g')) AS title "
            "FROM first_messages) "
            "UPDATE agent_sessions s SET title=left(n.title, 40) || "
            "CASE WHEN char_length(n.title)>40 THEN chr(8230) ELSE '' END "
            "FROM normalized n WHERE s.tenant_id=n.tenant_id AND s.id=n.session_id"
        )
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_conversation_turns_turn_presentation_role"), "conversation_turns", type_="check"
    )
    op.drop_column("conversation_turns", "presentation")
    op.drop_column("agent_sessions", "title")
