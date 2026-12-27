"""One operator-owned recovery gate; intentionally outside tenant-facing APIs."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class RecoveryStateRow(Base):
    __tablename__ = "operational_recovery_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="recovery_singleton"),
        CheckConstraint("state IN ('restoring','validated','released')", name="recovery_state"),
        CheckConstraint(
            (
                "jsonb_typeof(manifest) = 'object' AND octet_length(manifest::text) <= "
                "67108864 AND jsonb_typeof(quarantined) = 'object'"
            ),
            name="recovery_content",
        ),
        CheckConstraint(
            (
                "(state = 'restoring' AND validated_at IS NULL AND released_at IS NULL "
                "AND review_note IS NULL) OR (state = 'validated' AND validated_at IS "
                "NOT NULL AND released_at IS NULL AND review_note IS NULL) OR (state = "
                "'released' AND validated_at IS NOT NULL AND released_at IS NOT NULL "
                "AND review_note IS NOT NULL AND char_length(review_note) BETWEEN 1 AND 2000)"
            ),
            name="recovery_lifecycle",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    checkpoint_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(String(2000))
    manifest: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    quarantined: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
