from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.tasks import TaskMode

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TenantRow(Base):
    __tablename__ = "tenants"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)


class ProductRow(Base):
    __tablename__ = "products"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_products_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "sku", name="uq_products_tenant_sku"),
        CheckConstraint("char_length(sku) BETWEEN 1 AND 64", name="product_sku"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="product_name"),
        CheckConstraint("char_length(description) BETWEEN 1 AND 2000", name="product_description"),
        CheckConstraint("price_minor >= 0", name="product_price"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="product_currency"),
        CheckConstraint("category IN ('digital','home','daily','other')", name="product_category"),
        CheckConstraint("version > 0", name="product_version"),
        CheckConstraint(
            "published_revision IS NULL OR published_revision > 0",
            name="product_published_revision",
        ),
        CheckConstraint("archived_at IS NULL OR is_active = false", name="product_archived"),
        CheckConstraint(
            "jsonb_typeof(images) = 'array' AND jsonb_array_length(images) <= 8",
            name="product_images",
        ),
        CheckConstraint(
            "jsonb_typeof(specifications) = 'object' "
            "AND octet_length(specifications::text) <= 2048",
            name="product_specifications",
        ),
        Index("ix_products_tenant_active_sku_id", "tenant_id", "is_active", "sku", "id"),
        Index("ix_products_management_page", "tenant_id", "created_at", "id"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(2000), nullable=False)
    price_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False, server_default="other")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="1")
    published_revision: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    images: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    specifications: Mapped[dict[str, object]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CatalogProductDeletionRow(Base):
    __tablename__ = "catalog_product_deletions"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "product_id"], ["products.tenant_id", "products.id"],
                             name="fk_catalog_product_deletion_product", ondelete="RESTRICT"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"],
                             name="fk_catalog_product_deletion_customer", ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "product_id", name="uq_catalog_product_deletion_product"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    client_request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    expected_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    product_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    before_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ProductDraftRow(Base):
    __tablename__ = "product_drafts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name="fk_product_drafts_product",
            ondelete="CASCADE",
        ),
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="draft_name"),
        CheckConstraint("char_length(description) BETWEEN 1 AND 2000", name="draft_description"),
        CheckConstraint("price_minor >= 0", name="draft_price"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="draft_currency"),
        CheckConstraint("category IN ('digital','home','daily','other')", name="draft_category"),
        CheckConstraint("revision > 0", name="draft_revision"),
        CheckConstraint(
            "jsonb_typeof(images) = 'array' AND jsonb_array_length(images) <= 8",
            name="draft_images",
        ),
        CheckConstraint(
            "specifications IS NULL OR (jsonb_typeof(specifications) = 'object' "
            "AND octet_length(specifications::text) <= 2048)",
            name="draft_specifications",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(2000), nullable=False)
    price_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False, server_default="other")
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="1")
    images: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # NULL preserves the published facts of pre-existing or legacy-client drafts.
    specifications: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class CatalogMembershipRow(Base):
    __tablename__ = "catalog_memberships"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_catalog_memberships_customer",
            ondelete="RESTRICT",
        ),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="membership_subject"),
        CheckConstraint("role IN ('catalog_editor','catalog_manager')", name="membership_role"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class CatalogMembershipEventRow(Base):
    """Append-only record of explicit database-operator permission changes."""

    __tablename__ = "catalog_membership_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_catalog_membership_events_customer",
            ondelete="RESTRICT",
        ),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="access_subject"),
        CheckConstraint("role IN ('catalog_editor','catalog_manager')", name="access_role"),
        CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="access_reason"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)

    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class ImageAssetRow(Base):
    __tablename__ = "image_assets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_image_asset_customer",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_image_asset_request",
        ),
        UniqueConstraint("tenant_id", "blob_id", name="uq_image_asset_blob"),
        CheckConstraint("status IN ('pending', 'ready', 'failed')", name="image_asset_status"),
        CheckConstraint("source IN ('upload', 'generated', 'edited')", name="image_asset_source"),
        CheckConstraint(
            "media_type IN ('image/png', 'image/jpeg', 'image/webp')", name="image_asset_mime"
        ),
        CheckConstraint("byte_size BETWEEN 1 AND 16777216", name="image_asset_bytes"),
        CheckConstraint(
            "width > 0 AND height > 0 AND width::bigint * height <= 16000000",
            name="image_asset_pixels",
        ),
        CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$' AND request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="image_asset_hashes",
        ),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="image_asset_subject"),
        CheckConstraint(
            "(status = 'pending' AND lease_expires_at IS NOT NULL AND ready_at IS NULL) OR "
            "(status = 'ready' AND lease_expires_at IS NULL AND ready_at IS NOT NULL) OR "
            "(status = 'failed' AND lease_expires_at IS NULL AND ready_at IS NULL)",
            name="image_asset_lifecycle",
        ),
        Index("ix_image_assets_tenant_state", "tenant_id", "status", "created_at", "id"),
        Index("ix_image_assets_lease", "status", "lease_expires_at"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    client_request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    blob_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    media_type: Mapped[str] = mapped_column(String(32), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImageAssetAuditRow(Base):
    __tablename__ = "image_asset_audit"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            ["image_assets.tenant_id", "image_assets.id"],
            name="fk_image_asset_audit_asset",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "asset_id", name="uq_image_asset_audit_upload"),
        Index("ix_image_asset_audit_tenant_time", "tenant_id", "occurred_at", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ImageBlobAttemptRow(Base):
    __tablename__ = "image_blob_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            ["image_assets.tenant_id", "image_assets.id"],
            name="fk_image_blob_attempt_asset",
            ondelete="RESTRICT",
        ),
        CheckConstraint("byte_size BETWEEN 1 AND 16777216", name="image_blob_attempt_bytes"),
        Index("ix_image_blob_attempt_cleanup", "deleted_at", "created_at", "tenant_id", "blob_id"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    blob_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CatalogProposalRow(Base):
    __tablename__ = "catalog_proposals"
    __table_args__ = (
        Index(
            "ix_catalog_proposal_run",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "source_run_id",
            "created_at",
            "id",
            postgresql_where=text("source_run_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_proposal_customer",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_proposal_request",
        ),
        UniqueConstraint("tenant_id", "execution_request_id", name="uq_proposal_execution"),
        CheckConstraint(
            "status IN ('pending','applied','rejected','expired','stale')", name="proposal_status"
        ),
        CheckConstraint("(status = 'pending') = (finished_at IS NULL)", name="proposal_lifecycle"),
        CheckConstraint(
            "(status = 'applied') = (result_snapshot IS NOT NULL)", name="proposal_result"
        ),
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="proposal_digest"),
        CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="proposal_fingerprint"),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="proposal_subject"),
        CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' AND pg_column_size(input_snapshot) <= 32768",
            name="proposal_input",
        ),
        Index(
            "ix_proposals_owner", "tenant_id", "customer_id", "actor_subject", "created_at", "id"
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    source_run_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    client_request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    execution_request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    input_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    before_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    result_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    published_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImageProposalRow(Base):
    __tablename__ = "image_proposals"
    __table_args__ = (
        Index(
            "ix_image_proposal_run",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "source_run_id",
            "created_at",
            "id",
            postgresql_where=text("source_run_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_image_proposal_customer",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "job_id"],
            ["image_jobs.tenant_id", "image_jobs.id"],
            name="fk_image_proposal_job",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_image_proposal_request",
        ),
        UniqueConstraint("tenant_id", "execution_request_id", name="uq_image_proposal_execution"),
        CheckConstraint(
            "status IN ('pending','accepted','rejected','expired','stale')",
            name="image_proposal_status",
        ),
        CheckConstraint(
            "(status = 'pending') = (finished_at IS NULL)", name="image_proposal_lifecycle"
        ),
        CheckConstraint(
            "(status = 'accepted') = (job_id IS NOT NULL)", name="image_proposal_result"
        ),
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="image_proposal_digest"),
        CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'", name="image_proposal_fingerprint"
        ),
        CheckConstraint(
            "char_length(actor_subject) BETWEEN 1 AND 256", name="image_proposal_subject"
        ),
        CheckConstraint("char_length(model) BETWEEN 1 AND 256", name="image_proposal_model"),
        CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' AND pg_column_size(input_snapshot) <= 32768",
            name="image_proposal_input",
        ),
        CheckConstraint(
            "jsonb_typeof(reference_snapshot) = 'array' "
            "AND jsonb_array_length(reference_snapshot) <= 4",
            name="image_proposal_references",
        ),
        Index(
            "ix_image_proposals_owner",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "created_at",
            "id",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    source_run_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    client_request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    execution_request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    input_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    reference_snapshot: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    job_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)


class ImageJobRow(Base):
    __tablename__ = "image_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_image_job_customer",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            ["image_assets.tenant_id", "image_assets.id"],
            name="fk_image_job_output",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_image_job_request",
        ),
        UniqueConstraint("tenant_id", "asset_id", name="uq_image_job_asset"),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled','interrupted')",
            name="image_job_status",
        ),
        CheckConstraint(
            "jsonb_typeof(input_snapshot) = 'object' AND pg_column_size(input_snapshot) <= 32768",
            name="image_job_input",
        ),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="image_job_subject"),
        CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="image_job_fingerprint"),
        CheckConstraint(
            "(status = 'queued' AND started_at IS NULL "
            "AND lease_expires_at IS NULL AND finished_at IS NULL) OR "
            "(status = 'running' AND started_at IS NOT NULL "
            "AND lease_expires_at IS NOT NULL AND finished_at IS NULL) OR "
            "(status IN ('succeeded','failed','cancelled','interrupted') "
            "AND lease_expires_at IS NULL AND finished_at IS NOT NULL)",
            name="image_job_lifecycle",
        ),
        Index("ix_image_jobs_queue", "status", "created_at", "tenant_id", "id"),
        Index(
            "ix_image_jobs_owner", "tenant_id", "customer_id", "actor_subject", "created_at", "id"
        ),
        Index("ix_image_jobs_lease", "status", "lease_expires_at"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    client_request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    input_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    usage: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(512), nullable=True)


class CatalogCommandReceiptRow(Base):
    __tablename__ = "catalog_command_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name="fk_catalog_receipts_product",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_catalog_receipts_customer",
            ondelete="RESTRICT",
        ),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="receipt_subject"),
        CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="receipt_fingerprint"),
        CheckConstraint(
            "operation IN ('create','update','publish','unpublish','archive')",
            name="receipt_operation",
        ),
        CheckConstraint(
            "jsonb_typeof(result_snapshot) = 'object' "
            "AND octet_length(result_snapshot::text) <= 32768",
            name="receipt_snapshot",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    client_request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductAuditEventRow(Base):
    __tablename__ = "product_audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.id"],
            name="fk_product_audits_product",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "product_id", "version", name="uq_product_audits_version"),
        CheckConstraint("version > 0", name="audit_version"),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="audit_subject"),
        CheckConstraint(
            "operation IN ('create','update','publish','unpublish','archive')",
            name="audit_operation",
        ),
        CheckConstraint(
            "jsonb_typeof(after_snapshot) = 'object' "
            "AND octet_length(after_snapshot::text) <= 32768",
            name="audit_after",
        ),
        CheckConstraint(
            "before_snapshot IS NULL OR (jsonb_typeof(before_snapshot) = 'object' "
            "AND octet_length(before_snapshot::text) <= 32768)",
            name="audit_before",
        ),
        Index("ix_product_audits_product_version", "tenant_id", "product_id", "version"),
        Index("ix_product_audits_page", "tenant_id", "product_id", "occurred_at", "id"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    client_request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    before_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True),
        nullable=True,
    )
    after_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CustomerRow(Base):
    __tablename__ = "customers"

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)


class BrowserLoginPendingRow(Base):
    __tablename__ = "browser_login_pending"
    __table_args__ = (
        CheckConstraint("state_hash ~ '^[0-9a-f]{64}$'", name="login_state_hash"),
        CheckConstraint("binding_hash ~ '^[0-9a-f]{64}$'", name="login_binding_hash"),
        CheckConstraint("nonce_hash ~ '^[0-9a-f]{64}$'", name="login_nonce_hash"),
        CheckConstraint("code_verifier ~ '^[A-Za-z0-9._~-]{43,128}$'", name="login_verifier"),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '5 minutes'",
            name="login_lifetime",
        ),
        Index("ix_browser_login_pending_expiry", "expires_at", "state_hash"),
    )
    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    binding_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    nonce_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    code_verifier: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IdentitySubjectBindingRow(Base):
    __tablename__ = "identity_subject_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_identity_binding_customer",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "issuer", "customer_id", name="uq_identity_binding_customer"),
        UniqueConstraint(
            "tenant_id", "issuer", "actor_subject", "customer_id", name="uq_identity_binding_actor"
        ),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="identity_subject"),
        CheckConstraint("char_length(issuer) BETWEEN 1 AND 512", name="identity_issuer"),
    )
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(512), primary_key=True)
    actor_subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BrowserSessionRow(Base):
    __tablename__ = "browser_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "issuer", "actor_subject", "customer_id"],
            [
                "identity_subject_bindings.tenant_id",
                "identity_subject_bindings.issuer",
                "identity_subject_bindings.actor_subject",
                "identity_subject_bindings.customer_id",
            ],
            name="fk_browser_session_identity",
            ondelete="RESTRICT",
        ),
        CheckConstraint("session_hash ~ '^[0-9a-f]{64}$'", name="browser_session_hash"),
        CheckConstraint("csrf_hash ~ '^[0-9a-f]{64}$'", name="browser_csrf_hash"),
        CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '8 hours'",
            name="browser_lifetime",
        ),
        CheckConstraint("revoked_at IS NULL OR revoked_at >= created_at", name="browser_revoked"),
        Index("ix_browser_sessions_expiry", "expires_at", "session_hash"),
        Index("ix_browser_sessions_identity", "tenant_id", "issuer", "actor_subject", "expires_at"),
    )
    session_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    csrf_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrderRow(Base):
    __tablename__ = "orders"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_orders_customer",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "order_no", name="uq_orders_tenant_order_no"),
        CheckConstraint(
            "status IN ('pending_payment', 'paid', 'processing', 'shipped', "
            "'delivered', 'cancelled', 'refund_pending', 'refunded')",
            name="order_status",
        ),
        CheckConstraint(
            "(currency IS NULL AND total_amount_minor IS NULL) OR "
            "(currency IS NOT NULL AND total_amount_minor IS NOT NULL AND "
            "currency ~ '^[A-Z]{3}$' AND total_amount_minor >= 0)",
            name="order_money",
        ),
        Index(
            "ix_orders_tenant_customer_order_no",
            "tenant_id",
            "customer_id",
            "order_no",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    order_no: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    total_amount_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class OrderItemRow(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["orders.tenant_id", "orders.id"],
            name="fk_order_items_order",
            ondelete="RESTRICT",
        ),
        CheckConstraint("line_no > 0", name="order_item_line_no"),
        CheckConstraint(
            "char_length(sku_snapshot) BETWEEN 1 AND 64",
            name="order_item_sku_snapshot",
        ),
        CheckConstraint(
            "char_length(product_name_snapshot) BETWEEN 1 AND 200",
            name="order_item_product_name_snapshot",
        ),
        CheckConstraint("quantity > 0", name="order_item_quantity"),
        CheckConstraint("unit_price_minor >= 0", name="order_item_unit_price"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    line_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    product_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ShipmentRow(Base):
    __tablename__ = "shipments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["orders.tenant_id", "orders.id"],
            name="fk_shipments_order",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('label_created', 'in_transit', 'out_for_delivery', "
            "'delivered', 'exception')",
            name="shipment_status",
        ),
        Index(
            "ix_shipments_tenant_order_latest",
            "tenant_id",
            "order_id",
            "created_at",
            "id",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    carrier: Mapped[str] = mapped_column(String(100), nullable=False)
    tracking_number: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )
    estimated_delivery_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ShipmentEventRow(Base):
    __tablename__ = "shipment_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            name="fk_shipment_events_shipment",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_shipment_events_tenant_shipment_latest",
            "tenant_id",
            "shipment_id",
            "occurred_at",
            "id",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    shipment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    location: Mapped[str | None] = mapped_column(String(200), nullable=True)


class AgentRunUsageArchiveRow(Base):
    """Content-free recent usage retained after a conversation is deleted."""

    __tablename__ = "agent_run_usage_archive"
    __table_args__ = (
        CheckConstraint("charged_tokens >= 0", name="archived_run_charged_tokens"),
        Index("ix_agent_run_usage_archive_tenant_time", "tenant_id", "started_at"),
        Index(
            "ix_agent_run_usage_archive_owner_time",
            "tenant_id",
            "customer_id",
            "actor_subject",
            "started_at",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    charged_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)


class AgentSessionRow(Base):
    references: Mapped[dict[str, object]] = mapped_column(
        "session_references",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
        default=dict,
    )
    __tablename__ = "agent_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_agent_sessions_customer",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            "customer_id",
            "actor_subject",
            name="uq_agent_sessions_owner",
        ),
        CheckConstraint("status IN ('active', 'closed')", name="session_status"),
        CheckConstraint(
            "jsonb_typeof(session_references) = 'object' "
            "AND octet_length(session_references::text) <= 4096",
            name="session_references_size",
        ),
        CheckConstraint("version BETWEEN 0 AND 1000", name="session_version"),
        CheckConstraint("char_length(actor_subject) BETWEEN 1 AND 256", name="session_subject"),
        CheckConstraint(
            "created_at <= last_activity_at AND last_activity_at <= updated_at",
            name="session_timestamps",
        ),
        Index("ix_agent_sessions_owner_activity", "tenant_id", "customer_id", "last_activity_at"),
        Index("ix_agent_sessions_retention", "last_activity_at"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    title: Mapped[str | None] = mapped_column(String(41), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentRunRow(Base):
    step_content_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "ui_context IS NULL OR octet_length(ui_context::text) <= 8192",
            name="run_ui_context_bytes",
        ),
        CheckConstraint(
            "workflow_plan IS NULL OR octet_length(workflow_plan::text) <= 32768",
            name="run_workflow_plan_bytes",
        ),
        CheckConstraint(
            "response_mode IS NULL OR response_mode IN ('detailed','concise')",
            name="run_response_mode",
        ),
        CheckConstraint(
            "reasoning_effort IS NULL OR reasoning_effort IN ('low','medium','high','xhigh')",
            name="run_reasoning_effort",
        ),
        CheckConstraint(
            "task_mode IS NULL OR task_mode IN ('shopping','merchant_ops','aftersales')",
            name="run_task_mode",
        ),
        CheckConstraint("step_content_bytes BETWEEN 0 AND 262144", name="run_step_content"),
        CheckConstraint(
            "durable_message IS NULL OR octet_length(durable_message) BETWEEN 1 AND 32000",
            name="run_durable_message",
        ),
        CheckConstraint("claim_token IS NULL OR durable_message IS NOT NULL", name="run_claim"),
        Index(
            "ix_agent_runs_queued",
            "created_at",
            "id",
            postgresql_where=text(
                "status = 'running' AND durable_message IS NOT NULL AND claim_token IS NULL"
            ),
        ),
        Index("ix_agent_runs_admission", "tenant_id", "started_at"),
        CheckConstraint(
            "progress_sequence >= 0 AND stage IN "
            "('queued','model','tool','finalizing','cancelling',"
            "'succeeded','failed','interrupted') "
            "AND (tool_name IS NULL OR tool_name IN "
            "('get_order','get_order_status','search_products','get_product_detail','get_cart',"
            "'search_products_filtered','compare_products','quote_purchase_plan','search_policy',"
            "'get_aftersales_context','prepare_aftersales_request','get_merchant_overview',"
            "'list_customer_orders')) "
            "AND reserved_tokens >= 0 AND charged_tokens >= 0",
            name="run_progress_safe",
        ),
        ForeignKeyConstraint(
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
        UniqueConstraint("tenant_id", "id", "session_id", name="uq_agent_runs_session"),
        UniqueConstraint(
            "tenant_id",
            "customer_id",
            "actor_subject",
            "client_request_id",
            name="uq_agent_runs_client_request",
        ),
        UniqueConstraint(
            "tenant_id",
            "session_id",
            "session_version",
            name="uq_agent_runs_session_version",
        ),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'interrupted')",
            name="run_status",
        ),
        CheckConstraint("session_version BETWEEN 1 AND 1000", name="run_session_version"),
        CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="run_request_fingerprint"),
        CheckConstraint(
            "model_step_count >= 0 AND tool_call_count >= 0",
            name="run_counts",
        ),
        CheckConstraint(
            "created_at <= started_at AND started_at <= updated_at AND "
            "execution_deadline_at > started_at AND "
            "(completed_at IS NULL OR (completed_at >= started_at AND completed_at <= updated_at))",
            name="run_timestamps",
        ),
        CheckConstraint(
            "(status = 'running' AND completed_at IS NULL AND failure_category IS NULL "
            "AND retryable = false) OR "
            "(status = 'succeeded' AND completed_at IS NOT NULL AND failure_category IS NULL "
            "AND model_step_count >= 1 AND retryable = false) OR "
            "(status = 'failed' AND completed_at IS NOT NULL AND failure_category IS NOT NULL "
            "AND failure_category IN ('RUN_TIMEOUT', 'MODEL_TIMEOUT', 'MODEL_PROVIDER_FAILED', "
            "'MAX_STEPS_EXCEEDED', 'MAX_TOOL_CALLS_EXCEEDED', 'DUPLICATE_TOOL_CALL_ID', "
            "'DUPLICATE_TOOL_CALL', 'INVALID_MODEL_RESPONSE', 'MODEL_ANSWER_TOO_LARGE', "
            "'TASK_ACCESS_DENIED', 'INTERNAL_ERROR')) OR "
            "(status = 'interrupted' AND completed_at IS NOT NULL "
            "AND failure_category IS NOT NULL AND failure_category = 'INTERRUPTED')",
            name="run_terminal_state",
        ),
        Index(
            "uq_agent_runs_one_running",
            "tenant_id",
            "session_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index(
            "ix_agent_runs_expired_running",
            "execution_deadline_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    client_request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    durable_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    ui_context: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    workflow_plan: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    response_mode: Mapped[ResponseMode | None] = mapped_column(String(16), nullable=True)
    reasoning_effort: Mapped[ReasoningEffort | None] = mapped_column(String(16), nullable=True)
    task_mode: Mapped[TaskMode | None] = mapped_column(String(20), nullable=True)
    auto_task_mode: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    claim_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    session_version: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    execution_deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failure_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False, server_default="queued")
    progress_sequence: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    usage: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    charged_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    model_step_count: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_call_count: Mapped[int] = mapped_column(Integer, nullable=False)
    retryable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ConversationTurnRow(Base):
    __tablename__ = "conversation_turns"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id", "session_id"],
            ["agent_runs.tenant_id", "agent_runs.id", "agent_runs.session_id"],
            name="fk_conversation_turns_run_session",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "session_id",
            "sequence_no",
            name="uq_conversation_turns_sequence",
        ),
        UniqueConstraint("tenant_id", "run_id", "role", name="uq_conversation_turns_run_role"),
        CheckConstraint(
            "presentation IS NULL OR "
            "(role = 'assistant' AND jsonb_typeof(presentation) = 'object')",
            name="turn_presentation_role",
        ),
        CheckConstraint("role IN ('user', 'assistant')", name="turn_role"),
        CheckConstraint("sequence_no BETWEEN 1 AND 2000", name="turn_sequence"),
        CheckConstraint(
            "octet_length(content) BETWEEN 1 AND 32768 AND "
            "(role <> 'user' OR (char_length(content) <= 8000 AND octet_length(content) <= 32000))",
            name="turn_content_size",
        ),
        CheckConstraint("btrim(content, E' \\t\\r\\n') <> ''", name="turn_nonblank_content"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    presentation: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# Register commerce tables after Base and the referenced legacy tables exist.
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    account_models as account_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    address_book_models as address_book_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    aftersales_models as aftersales_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    agent_task_models as agent_task_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    cart_proposal_models as cart_proposal_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    dispatch_proposal_models as dispatch_proposal_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    execution_models as execution_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    fulfillment_models as fulfillment_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    merchant_notification_models as merchant_notification_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    payment_models as payment_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    payment_review_models as payment_review_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    portfolio_refund_models as portfolio_refund_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    purchasing_models as purchasing_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    reconciliation_models as reconciliation_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    reconciliation_review_models as reconciliation_review_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    recovery_models as _recovery_models,  # noqa: F401
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    refund_notification_models as refund_notification_models,
)
from ecommerce_agent.infrastructure.database import (  # noqa: E402
    refund_review_models as refund_review_models,
)
