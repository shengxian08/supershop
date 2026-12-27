"""Independent simulated channel observations, retained across Demo restarts."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class PortfolioSyntheticRefundRow(Base):
    __tablename__ = "portfolio_synthetic_refunds"
    __table_args__ = (
        CheckConstraint(
            "total_minor BETWEEN 1 AND 100000000 AND refund_minor = total_minor "
            "AND currency = 'CNY'",
            name="synthetic_refund_amount",
        ),
        CheckConstraint(
            "char_length(transaction_id) BETWEEN 1 AND 80", name="synthetic_refund_binding"
        ),
    )

    refund_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    payment_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    transaction_id: Mapped[str] = mapped_column(String(80), nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    refund_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    channel_refund_id: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
