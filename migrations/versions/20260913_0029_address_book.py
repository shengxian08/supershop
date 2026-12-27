"""Private customer address books with scoped metadata-only mutation receipts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260913_0029"
down_revision: str | None = "20260913_0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text("""

CREATE TABLE customer_address_books (
        tenant_id UUID NOT NULL,
        customer_id UUID NOT NULL,
        actor_subject VARCHAR(256) NOT NULL,
        version BIGINT NOT NULL,
        entries JSONB NOT NULL,
        default_address_id UUID,
        CONSTRAINT pk_customer_address_books PRIMARY KEY (tenant_id, customer_id,
actor_subject),
        CONSTRAINT fk_customer_address_books_tenant_id_customers FOREIGN KEY(tenant_id,
customer_id) REFERENCES customers (tenant_id, id) ON DELETE CASCADE,
        CONSTRAINT ck_customer_address_books_address_book_version CHECK (version BETWEEN 0
AND 9000000000000),
        CONSTRAINT ck_customer_address_books_address_book_subject CHECK
(char_length(actor_subject) BETWEEN 1 AND 256),
        CONSTRAINT ck_customer_address_books_address_book_entries CHECK
(jsonb_typeof(entries) = 'array' AND jsonb_array_length(entries) <= 20 AND
octet_length(entries::text) <= 65536)
)

    """)
    )
    op.execute(
        sa.text("""

CREATE TABLE customer_address_receipts (
        tenant_id UUID NOT NULL,
        customer_id UUID NOT NULL,
        actor_subject VARCHAR(256) NOT NULL,
        client_request_id UUID NOT NULL,
        address_id UUID NOT NULL,
        operation VARCHAR(16) NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        version BIGINT NOT NULL,
        trace_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_customer_address_receipts PRIMARY KEY (tenant_id, customer_id,
actor_subject, client_request_id),
        CONSTRAINT fk_customer_address_receipts_tenant_id_customer_address_books FOREIGN
KEY(tenant_id, customer_id, actor_subject) REFERENCES customer_address_books (tenant_id,
customer_id, actor_subject) ON DELETE CASCADE,
        CONSTRAINT uq_address_receipt_version UNIQUE (tenant_id, customer_id,
actor_subject, version),
        CONSTRAINT ck_customer_address_receipts_address_receipt_version CHECK (version
BETWEEN 1 AND 9000000000000),
        CONSTRAINT ck_customer_address_receipts_address_receipt_operation CHECK (operation
IN ('create','update','delete','default')),
        CONSTRAINT ck_customer_address_receipts_address_receipt_fingerprint CHECK
(fingerprint ~ '^[0-9a-f]{64}$')
)

    """)
    )


def downgrade() -> None:
    op.drop_table("customer_address_receipts")
    op.drop_table("customer_address_books")
