"""Durable authenticated refund inbox and immutable per-refund callback URL."""

import sqlalchemy as sa
from alembic import op

revision = "20260913_0022"
down_revision = "20260913_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("refunds", sa.Column("notify_url", sa.String(2048), nullable=True))
    op.execute(
        """
        CREATE TABLE refund_notifications (
        tenant_id UUID NOT NULL,
        id UUID NOT NULL,
        refund_id UUID NOT NULL,
        provider_key VARCHAR(100) NOT NULL,
        event_id VARCHAR(128) NOT NULL,
        digest VARCHAR(64) NOT NULL,
        hint VARCHAR(16) NOT NULL,
        channel_refund_id VARCHAR(80) NOT NULL,
        state VARCHAR(16) NOT NULL,
        attempts INTEGER NOT NULL,
        failure_code VARCHAR(40),
        lease UUID,
        lease_until TIMESTAMP WITH TIME ZONE,
        next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_refund_notifications PRIMARY KEY (tenant_id, id),
        CONSTRAINT fk_refund_notifications_tenant_id_refunds FOREIGN KEY(tenant_id,
            refund_id) REFERENCES refunds (tenant_id, id) ON DELETE RESTRICT,
        CONSTRAINT uq_refund_notification_event UNIQUE (provider_key, event_id),
        CONSTRAINT ck_refund_notifications_refund_notification_digest CHECK (digest ~
            '^[0-9a-f]{64}$'),
        CONSTRAINT ck_refund_notifications_refund_notification_state CHECK (state IN
            ('pending','done','failed') AND hint IN ('succeeded','closed','abnormal')),
        CONSTRAINT ck_refund_notifications_refund_notification_lease CHECK ((lease IS NULL)
            = (lease_until IS NULL) AND attempts BETWEEN 0 AND 3)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_refund_notification_due ON refund_notifications (provider_key,
            state, next_attempt_at, id)
        """
    )
    op.execute(
        """
        CREATE INDEX ix_refund_notification_refund ON refund_notifications (tenant_id,
            refund_id)
        """
    )


def downgrade() -> None:
    op.drop_table("refund_notifications")
    op.drop_column("refunds", "notify_url")
