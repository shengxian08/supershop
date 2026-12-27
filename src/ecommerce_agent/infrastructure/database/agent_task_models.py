"""Versioned policy sources and fixed-content aftersale proposals."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class AgentPolicyRow(Base):
    __tablename__ = "agent_policies"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        UniqueConstraint("tenant_id", "policy_key", "version"),
        CheckConstraint(
            "version>=1 AND char_length(text) BETWEEN 1 AND 10000", name="agent_policy_content"
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until>effective_from", name="agent_policy_period"
        ),
        Index("ix_agent_policy_lookup", "tenant_id", "policy_key", "published"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    policy_key: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    source: Mapped[str] = mapped_column(String(500), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published: Mapped[bool] = mapped_column(Boolean, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    publisher_subject: Mapped[str] = mapped_column(String(256), nullable=False)


class AgentAfterSaleProposalRow(Base):
    __tablename__ = "agent_aftersale_proposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "order_id"], ["order_checkouts.tenant_id", "order_checkouts.order_id"]
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_run_id"], ["agent_runs.tenant_id", "agent_runs.id"]
        ),
        UniqueConstraint("tenant_id", "customer_id", "actor_subject", "client_request_id"),
        CheckConstraint(
            "status IN ('pending','confirmed','rejected','expired')",
            name="agent_aftersale_proposal_status",
        ),
        CheckConstraint(
            "digest ~ '^[0-9a-f]{64}$' AND fingerprint ~ '^[0-9a-f]{64}$'",
            name="agent_aftersale_proposal_digest",
        ),
        CheckConstraint(
            (
                "(status='pending' AND finished_at IS NULL AND result_snapsho"
                "t IS NULL) OR (status='confirmed' AND finished_at IS NOT NUL"
                "L AND result_snapshot IS NOT NULL) OR (status IN ('rejected'"
                ",'expired') AND finished_at IS NOT NULL AND result_snapshot "
                "IS NULL)"
            ),
            name="agent_aftersale_proposal_terminal",
        ),
        Index(
            "ix_agent_aftersale_proposals_owner",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "created_at",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    client_request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    order_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    source_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    order_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    result_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
