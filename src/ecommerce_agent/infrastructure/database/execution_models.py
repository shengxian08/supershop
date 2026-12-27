from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class ExecutionStepRow(Base):
    __tablename__ = "agent_run_steps"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"], ["agent_runs.tenant_id", "agent_runs.id"], ondelete="CASCADE"
        ),
        CheckConstraint(
            "sequence BETWEEN 1 AND 2000 AND model_step BETWEEN 1 AND 1000", name="step_counts"
        ),
        CheckConstraint(
            "kind IN ('model', 'tool') AND sequence = model_step * 2 - "
            "CASE WHEN kind='model' THEN 1 ELSE 0 END",
            name="step_sequence",
        ),
        CheckConstraint("access IN ('customer', 'catalog', 'manager')", name="step_access"),
        CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="step_status"),
        CheckConstraint(
            "content_bytes BETWEEN 0 AND 16384 AND octet_length(display::text) <= 32768",
            name="step_content",
        ),
        CheckConstraint(
            "(status='running' AND completed_at IS NULL AND duration_ms IS NULL "
            "AND finish_fingerprint IS NULL AND error IS NULL) OR "
            "(status<>'running' AND completed_at >= started_at "
            "AND duration_ms BETWEEN 0 AND 86400000 AND finish_fingerprint IS NOT NULL)",
            name="step_terminal",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_step: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    tool_name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    access: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    display: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    content_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    start_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    finish_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)


class CodeTraceRow(Base):
    __tablename__ = "agent_code_trace"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"], ["agent_runs.tenant_id", "agent_runs.id"], ondelete="CASCADE",
        ),
        CheckConstraint("sequence BETWEEN 1 AND 512", name="trace_sequence"),
        CheckConstraint("octet_length(payload::text) <= 16384", name="trace_payload"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
