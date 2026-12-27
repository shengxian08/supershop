"""Bounded private address aggregate and metadata-only immutable command receipts."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ecommerce_agent.infrastructure.database.models import Base


class AddressBookRow(Base):
    __tablename__ = "customer_address_books"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("version BETWEEN 0 AND 9000000000000", name="address_book_version"),
        CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="address_book_subject"
        ),
        CheckConstraint(
            "jsonb_typeof(entries) = 'array' AND jsonb_array_length(entries) <= 20 "
            "AND octet_length(entries::text) <= 65536",
            name="address_book_entries",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    entries: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    default_address_id: Mapped[UUID | None] = mapped_column(Uuid)


class AddressReceiptRow(Base):
    __tablename__ = "customer_address_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "actor_subject"],
            [
                "customer_address_books.tenant_id",
                "customer_address_books.customer_id",
                "customer_address_books.actor_subject",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "version",
            name="uq_address_receipt_version",
        ),
        CheckConstraint("version BETWEEN 1 AND 9000000000000", name="address_receipt_version"),
        CheckConstraint(
            "operation IN ('create','update','delete','default')", name="address_receipt_operation"
        ),
        CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="address_receipt_fingerprint"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    client_request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    address_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
