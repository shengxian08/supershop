"""agent_sessions

Revision ID: 20260904_0004
Revises: 20260904_0003
Create Date: 2026-09-04 15:34:47.429280
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260904_0004"
down_revision: str | None = "20260904_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_sessions",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'closed')", name=op.f("ck_agent_sessions_session_status")
        ),
        sa.CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256",
            name=op.f("ck_agent_sessions_session_subject"),
        ),
        sa.CheckConstraint(
            "created_at <= last_activity_at AND last_activity_at <= updated_at",
            name=op.f("ck_agent_sessions_session_timestamps"),
        ),
        sa.CheckConstraint(
            "version BETWEEN 0 AND 1000", name=op.f("ck_agent_sessions_session_version")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_agent_sessions_customer",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_agent_sessions")),
        sa.UniqueConstraint(
            "tenant_id", "id", "customer_id", "actor_subject", name="uq_agent_sessions_owner"
        ),
    )
    op.create_index(
        "ix_agent_sessions_owner_activity",
        "agent_sessions",
        ["tenant_id", "customer_id", "last_activity_at"],
        unique=False,
    )
    op.create_index(
        "ix_agent_sessions_retention", "agent_sessions", ["last_activity_at"], unique=False
    )
    op.create_table(
        "agent_runs",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("actor_subject", sa.String(length=256), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("client_request_id", sa.Uuid(), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("session_version", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("execution_deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failure_category", sa.String(length=32), nullable=True),
        sa.Column("model_step_count", sa.Integer(), nullable=False),
        sa.Column("tool_call_count", sa.Integer(), nullable=False),
        sa.Column("retryable", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(status = 'running' AND completed_at IS NULL AND failure_category IS NULL "
            "AND retryable = false) OR "
            "(status = 'succeeded' AND completed_at IS NOT NULL AND failure_category IS NULL "
            "AND model_step_count >= 1 AND retryable = false) OR "
            "(status = 'failed' AND completed_at IS NOT NULL AND failure_category IS NOT NULL "
            "AND failure_category IN ('RUN_TIMEOUT', 'MODEL_TIMEOUT', 'MODEL_PROVIDER_FAILED', "
            "'MAX_STEPS_EXCEEDED', 'MAX_TOOL_CALLS_EXCEEDED', 'DUPLICATE_TOOL_CALL_ID', "
            "'DUPLICATE_TOOL_CALL', 'INVALID_MODEL_RESPONSE', 'MODEL_ANSWER_TOO_LARGE', "
            "'INTERNAL_ERROR')) OR "
            "(status = 'interrupted' AND completed_at IS NOT NULL "
            "AND failure_category IS NOT NULL AND failure_category = 'INTERRUPTED')",
            name=op.f("ck_agent_runs_run_terminal_state"),
        ),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_agent_runs_run_request_fingerprint"),
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'interrupted')",
            name=op.f("ck_agent_runs_run_status"),
        ),
        sa.CheckConstraint(
            "created_at <= started_at AND started_at <= updated_at AND "
            "execution_deadline_at > started_at AND "
            "(completed_at IS NULL OR (completed_at >= started_at AND completed_at <= updated_at))",
            name=op.f("ck_agent_runs_run_timestamps"),
        ),
        sa.CheckConstraint(
            "model_step_count >= 0 AND tool_call_count >= 0", name=op.f("ck_agent_runs_run_counts")
        ),
        sa.CheckConstraint(
            "session_version BETWEEN 1 AND 1000", name=op.f("ck_agent_runs_run_session_version")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "session_id", "customer_id", "actor_subject"],
            [
                "agent_sessions.tenant_id",
                "agent_sessions.id",
                "agent_sessions.customer_id",
                "agent_sessions.actor_subject",
            ],
            name="fk_agent_runs_session_owner",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_agent_runs")),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_agent_runs_client_request",
        ),
        sa.UniqueConstraint("tenant_id", "id", "session_id", name="uq_agent_runs_session"),
        sa.UniqueConstraint(
            "tenant_id", "session_id", "session_version", name="uq_agent_runs_session_version"
        ),
    )
    op.create_index(
        "ix_agent_runs_expired_running",
        "agent_runs",
        ["execution_deadline_at"],
        unique=False,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "uq_agent_runs_one_running",
        "agent_runs",
        ["tenant_id", "session_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_table(
        "conversation_turns",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "btrim(content, E' \\t\\r\\n') <> ''",
            name=op.f("ck_conversation_turns_turn_nonblank_content"),
        ),
        sa.CheckConstraint(
            "octet_length(content) BETWEEN 1 AND 32768 AND "
            "(role <> 'user' OR (char_length(content) <= 8000 AND octet_length(content) <= 32000))",
            name=op.f("ck_conversation_turns_turn_content_size"),
        ),
        sa.CheckConstraint(
            "role IN ('user', 'assistant')", name=op.f("ck_conversation_turns_turn_role")
        ),
        sa.CheckConstraint(
            "sequence_no BETWEEN 1 AND 2000", name=op.f("ck_conversation_turns_turn_sequence")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id", "session_id"],
            ["agent_runs.tenant_id", "agent_runs.id", "agent_runs.session_id"],
            name="fk_conversation_turns_run_session",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "id", name=op.f("pk_conversation_turns")),
        sa.UniqueConstraint("tenant_id", "run_id", "role", name="uq_conversation_turns_run_role"),
        sa.UniqueConstraint(
            "tenant_id", "session_id", "sequence_no", name="uq_conversation_turns_sequence"
        ),
    )


def downgrade() -> None:
    op.drop_table("conversation_turns")
    op.drop_index(
        "uq_agent_runs_one_running",
        table_name="agent_runs",
        postgresql_where=sa.text("status = 'running'"),
    )
    op.drop_index(
        "ix_agent_runs_expired_running",
        table_name="agent_runs",
        postgresql_where=sa.text("status = 'running'"),
    )
    op.drop_table("agent_runs")
    op.drop_index("ix_agent_sessions_retention", table_name="agent_sessions")
    op.drop_index("ix_agent_sessions_owner_activity", table_name="agent_sessions")
    op.drop_table("agent_sessions")
