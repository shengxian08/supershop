"""Whole-order aftersales, immutable receipts and original-transaction refunds."""

from alembic import op

revision = "20260913_0021"
down_revision = "20260912_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE aftersales (
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            order_id UUID NOT NULL,
            payment_id UUID NOT NULL,
            customer_id UUID NOT NULL,
            actor_subject VARCHAR(256) NOT NULL,
            order_no VARCHAR(64) NOT NULL,
            status VARCHAR(32) NOT NULL,
            amount_minor BIGINT NOT NULL,
            currency VARCHAR(3) NOT NULL,
            reason VARCHAR(500) NOT NULL,
            items JSONB NOT NULL,
            return_required BOOLEAN NOT NULL,
            return_instructions VARCHAR(1000),
            carrier VARCHAR(100),
            tracking_no VARCHAR(100),
            merchant_note VARCHAR(500),
            restocked BOOLEAN NOT NULL,
            version BIGINT NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT pk_aftersales PRIMARY KEY (tenant_id, id),
            CONSTRAINT fk_aftersales_tenant_id_order_checkouts FOREIGN KEY(tenant_id, order_id)
                REFERENCES order_checkouts (tenant_id, order_id) ON DELETE RESTRICT,
            CONSTRAINT fk_aftersales_tenant_id_payments FOREIGN KEY(tenant_id, payment_id)
                REFERENCES payments (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_aftersales_aftersale_status CHECK (status IN
                ('requested','return_required','return_in_transit','refund_queued','refund_processing','refunded','rejected','withdrawn','review')),
            CONSTRAINT ck_aftersales_aftersale_amount_version CHECK (amount_minor BETWEEN 1 AND
                100000000 AND currency = 'CNY' AND version >= 1),
            CONSTRAINT ck_aftersales_aftersale_snapshot CHECK (char_length(reason) BETWEEN 1 AND
                500 AND jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1
                AND 50)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_aftersale_owner ON aftersales (tenant_id, customer_id, actor_subject,
                id)
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX uq_aftersale_active ON aftersales (tenant_id, order_id) WHERE status
                NOT IN ('rejected','withdrawn')
        """
    )
    op.execute(
        """
        CREATE TABLE refunds (
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            case_id UUID NOT NULL,
            order_id UUID NOT NULL,
            payment_id UUID NOT NULL,
            provider_key VARCHAR(100) NOT NULL,
            transaction_id VARCHAR(80) NOT NULL,
            total_minor BIGINT NOT NULL,
            refund_minor BIGINT NOT NULL,
            currency VARCHAR(3) NOT NULL,
            approver_customer_id UUID NOT NULL,
            approver_subject VARCHAR(256) NOT NULL,
            state VARCHAR(16) NOT NULL,
            channel_refund_id VARCHAR(80),
            failure_code VARCHAR(40),
            submitted_at TIMESTAMP WITH TIME ZONE,
            attempts INTEGER NOT NULL,
            failures INTEGER NOT NULL,
            lease UUID,
            lease_until TIMESTAMP WITH TIME ZONE,
            next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT pk_refunds PRIMARY KEY (tenant_id, id),
            CONSTRAINT fk_refunds_tenant_id_aftersales FOREIGN KEY(tenant_id, case_id)
                REFERENCES aftersales (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fk_refunds_tenant_id_payments FOREIGN KEY(tenant_id, payment_id)
                REFERENCES payments (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT uq_refund_global_id UNIQUE (id),
            CONSTRAINT uq_refund_case UNIQUE (tenant_id, case_id),
            CONSTRAINT uq_refund_payment UNIQUE (tenant_id, payment_id),
            CONSTRAINT uq_refund_channel UNIQUE (provider_key, channel_refund_id),
            CONSTRAINT ck_refunds_refund_state CHECK (state IN
                ('queued','processing','succeeded','review')),
            CONSTRAINT ck_refunds_refund_amount CHECK (refund_minor = total_minor AND
                total_minor BETWEEN 1 AND 100000000 AND currency = 'CNY'),
            CONSTRAINT ck_refunds_refund_lease CHECK ((lease IS NULL) = (lease_until IS NULL)
                AND attempts >= 0 AND failures >= 0),
            CONSTRAINT ck_refunds_refund_binding CHECK (char_length(transaction_id) BETWEEN 1
                AND 80 AND char_length(provider_key) BETWEEN 1 AND 100)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_refund_due ON refunds (provider_key, state, next_attempt_at, id)
        """
    )
    op.execute(
        """
        CREATE TABLE aftersale_events (
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            case_id UUID NOT NULL,
            actor_customer_id UUID NOT NULL,
            actor_subject VARCHAR(256) NOT NULL,
            actor_role VARCHAR(16) NOT NULL,
            action VARCHAR(32) NOT NULL,
            note VARCHAR(500),
            trace_id UUID NOT NULL,
            occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT pk_aftersale_events PRIMARY KEY (tenant_id, id),
            CONSTRAINT fk_aftersale_events_tenant_id_aftersales FOREIGN KEY(tenant_id, case_id)
                REFERENCES aftersales (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_aftersale_events_aftersale_event_role CHECK (actor_role IN
                ('customer','merchant','system'))
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_aftersale_events ON aftersale_events (tenant_id, case_id, occurred_at,
                id)
        """
    )
    op.execute(
        """
        CREATE TABLE aftersale_receipts (
            tenant_id UUID NOT NULL,
            customer_id UUID NOT NULL,
            actor_subject VARCHAR(256) NOT NULL,
            request_id UUID NOT NULL,
            case_id UUID NOT NULL,
            merchant BOOLEAN NOT NULL,
            fingerprint VARCHAR(64) NOT NULL,
            result JSONB NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT pk_aftersale_receipts PRIMARY KEY (tenant_id, customer_id, actor_subject,
                request_id),
            CONSTRAINT fk_aftersale_receipts_tenant_id_aftersales FOREIGN KEY(tenant_id,
                case_id) REFERENCES aftersales (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_aftersale_receipts_aftersale_receipt_result CHECK (fingerprint ~
                '^[0-9a-f]{64}$' AND jsonb_typeof(result) = 'object' AND pg_column_size(result)
                <= 131072)
        )
        """
    )
    op.drop_constraint(op.f("ck_orders_order_status"), "orders", type_="check")
    op.create_check_constraint(
        "order_status",
        "orders",
        "status IN ('pending_payment','paid','processing','shipped','delivered',"
        "'cancelled','refund_pending','refunded')",
    )
    op.drop_constraint(
        op.f("ck_inventory_events_inventory_event_operation"), "inventory_events", type_="check"
    )
    op.create_check_constraint(
        "inventory_event_operation",
        "inventory_events",
        "operation IN ('adjust','reserve','release','consume','return')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_orders_order_status"), "orders", type_="check")
    op.create_check_constraint(
        "order_status",
        "orders",
        "status IN ('pending_payment','paid','processing','shipped','delivered','cancelled')",
    )
    op.drop_constraint(
        op.f("ck_inventory_events_inventory_event_operation"), "inventory_events", type_="check"
    )
    op.create_check_constraint(
        "inventory_event_operation",
        "inventory_events",
        "operation IN ('adjust','reserve','release','consume')",
    )
    op.drop_table("aftersale_receipts")
    op.drop_table("aftersale_events")
    op.drop_table("refunds")
    op.drop_table("aftersales")
