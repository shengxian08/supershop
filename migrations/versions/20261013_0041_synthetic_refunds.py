"""Persist independent simulated channel refunds for the portfolio Demo."""

import sqlalchemy as sa
from alembic import op

revision = "20261013_0041"
down_revision = "20261013_0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "portfolio_synthetic_refunds",
        sa.Column("refund_id", sa.Uuid(), primary_key=True),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("transaction_id", sa.String(80), nullable=False),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("refund_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("channel_refund_id", sa.String(80), nullable=False, unique=True),
        sa.Column(
            "accepted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "total_minor BETWEEN 1 AND 100000000 AND refund_minor = total_minor "
            "AND currency = 'CNY'",
            name="synthetic_refund_amount",
        ),
        sa.CheckConstraint(
            "char_length(transaction_id) BETWEEN 1 AND 80", name="synthetic_refund_binding"
        ),
    )


def downgrade() -> None:
    op.drop_table("portfolio_synthetic_refunds")
