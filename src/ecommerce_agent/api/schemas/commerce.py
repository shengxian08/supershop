from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ecommerce_agent.commerce.shopping import ProductSpecifications


class CatalogAccessResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    role: Literal["catalog_editor", "catalog_manager"] | None


class ProductImageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    asset_id: UUID
    alt: str = Field(min_length=1, max_length=200, strict=True)


class StorefrontProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    product_id: UUID
    sku: str
    name: str
    price_minor: int
    currency: str
    category: Literal["digital", "home", "daily", "other"]
    images: tuple[ProductImageResponse, ...] = Field(default=(), max_length=8)


class StorefrontDetailResponse(StorefrontProductResponse):
    description: str
    specifications: ProductSpecifications = Field(default_factory=ProductSpecifications)


class StorefrontPageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    items: tuple[StorefrontProductResponse, ...]
    has_more: bool
    next_cursor: str | None


class ProductContentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200, strict=True)
    description: str = Field(min_length=1, max_length=2000, strict=True)
    price_minor: int = Field(ge=0, le=9_000_000_000_000, strict=True)
    currency: str = Field(pattern=r"^[A-Z]{3}$", strict=True)
    images: tuple[ProductImageResponse, ...] | None = Field(default=None, max_length=8)
    category: Literal["digital", "home", "daily", "other"] | None = None
    specifications: ProductSpecifications | None = None


class CreateProductRequest(ProductContentRequest):
    client_request_id: UUID
    sku: str = Field(min_length=1, max_length=64, strict=True)


class UpdateProductRequest(ProductContentRequest):
    client_request_id: UUID
    expected_version: int = Field(ge=1, le=2_147_483_647, strict=True)


class ProductStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: UUID
    expected_version: int = Field(ge=1, le=2_147_483_647, strict=True)


class ProductRemovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    product_id: UUID
    client_request_id: UUID
    version: int = Field(ge=1)
    deleted: Literal[True]
    replayed: bool


class CatalogProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    product_id: UUID
    sku: str
    name: str
    description: str
    price_minor: int
    currency: str
    category: Literal["digital", "home", "daily", "other"] = "other"
    status: Literal["draft", "active", "archived"]
    version: int
    draft_revision: int
    published_revision: int | None
    has_unpublished_changes: bool
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    images: tuple[ProductImageResponse, ...] = Field(default=(), max_length=8)
    specifications: ProductSpecifications = Field(default_factory=ProductSpecifications)


class CatalogMutationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    product: CatalogProductResponse
    operation: Literal["create", "update", "publish", "unpublish", "archive"]
    client_request_id: UUID
    replayed: bool


class CatalogProductPageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    items: tuple[CatalogProductResponse, ...]
    has_more: bool
    next_cursor: str | None


class CatalogAuditEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    event_id: UUID
    product_id: UUID
    operation: Literal["create", "update", "publish", "unpublish", "archive"]
    actor_subject: str
    client_request_id: UUID
    trace_id: UUID
    version: int
    before: CatalogProductResponse | None
    after: CatalogProductResponse
    occurred_at: datetime


class CatalogAuditPageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")
    items: tuple[CatalogAuditEventResponse, ...]
    has_more: bool
    next_cursor: str | None


class CatalogErrorDetail(BaseModel):
    code: str
    message: str


class CatalogErrorResponse(BaseModel):
    status: Literal["error"] = "error"
    error: CatalogErrorDetail
