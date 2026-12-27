"""Transport-independent catalog management commands and immutable observations."""

import base64
import binascii
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

type CatalogOperation = Literal["create", "update", "publish", "unpublish", "archive"]
type CatalogStatus = Literal["draft", "active", "archived"]
type CatalogRole = Literal["catalog_editor", "catalog_manager"]
type ProductCategory = Literal["digital", "home", "daily", "other"]


def parse_product_category(value: str) -> ProductCategory:
    if value == "digital":
        return "digital"
    if value == "home":
        return "home"
    if value == "daily":
        return "daily"
    if value == "other":
        return "other"
    raise ValueError("Invalid product category")


@dataclass(frozen=True, slots=True)
class CatalogAccessView:
    role: CatalogRole | None


type CatalogErrorCode = Literal[
    "FORBIDDEN",
    "PRODUCT_NOT_FOUND",
    "PRODUCT_VERSION_CONFLICT",
    "PRODUCT_SKU_CONFLICT",
    "PRODUCT_STATE_CONFLICT",
    "IDEMPOTENCY_CONFLICT",
    "INVALID_CATALOG_INPUT",
    "CATALOG_STORAGE_UNAVAILABLE",
]

_MESSAGES: dict[CatalogErrorCode, str] = {
    "FORBIDDEN": "Catalog access is not permitted.",
    "PRODUCT_NOT_FOUND": "Product was not found.",
    "PRODUCT_VERSION_CONFLICT": "Product version has changed.",
    "PRODUCT_SKU_CONFLICT": "Product SKU is already in use.",
    "PRODUCT_STATE_CONFLICT": "Product operation is not allowed in its current state.",
    "IDEMPOTENCY_CONFLICT": "Request identifier was used for different catalog input.",
    "INVALID_CATALOG_INPUT": "Catalog input is invalid.",
    "CATALOG_STORAGE_UNAVAILABLE": "Catalog storage is unavailable.",
}


class CatalogManagementError(Exception):
    def __init__(self, code: CatalogErrorCode) -> None:
        self.code = code
        self.message = _MESSAGES[code]
        super().__init__(self.message)


def clean_catalog_text(value: str, maximum: int, *, paragraphs: bool = False) -> str:
    if not isinstance(value, str):
        raise CatalogManagementError("INVALID_CATALOG_INPUT")
    if paragraphs:
        value = value.replace("\r\n", "\n").replace("\r", "\n")
    if any(
        unicodedata.category(c).startswith("C") and not (paragraphs and c in "\n\t") for c in value
    ):
        raise CatalogManagementError("INVALID_CATALOG_INPUT")
    value = value.strip()
    if not 1 <= len(value) <= maximum:
        raise CatalogManagementError("INVALID_CATALOG_INPUT")
    return value


@dataclass(frozen=True, slots=True)
class ProductImageReference:
    asset_id: UUID
    alt: str

    def __post_init__(self) -> None:
        if not isinstance(self.asset_id, UUID):
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        object.__setattr__(self, "alt", clean_catalog_text(self.alt, 200))


def normalize_catalog_specifications(value: dict[str, object]) -> dict[str, object]:
    # Imported at command-validation time: shopping's public facts also depend on
    # catalog image references, so importing that model during module loading cycles.
    from pydantic import ValidationError

    from ecommerce_agent.commerce.shopping import ProductSpecifications

    try:
        normalized = ProductSpecifications.model_validate(value).model_dump(
            mode="json", exclude_defaults=True,
        )
    except (ValidationError, TypeError):
        raise CatalogManagementError("INVALID_CATALOG_INPUT") from None
    if len(json.dumps(normalized, ensure_ascii=False).encode("utf-8")) > 2048:
        raise CatalogManagementError("INVALID_CATALOG_INPUT")
    return normalized


@dataclass(frozen=True, slots=True)
class ProductContent:
    name: str
    description: str
    price_minor: int
    currency: str
    images: tuple[ProductImageReference, ...] | None = None
    category: ProductCategory | None = None
    specifications: dict[str, object] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", clean_catalog_text(self.name, 200))
        if self.images is not None and (
            not isinstance(self.images, tuple) or len(self.images) > 8
            or any(not isinstance(image, ProductImageReference) for image in self.images)
            or len({image.asset_id for image in self.images}) != len(self.images)
        ):
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        object.__setattr__(
            self, "description", clean_catalog_text(self.description, 2000, paragraphs=True)
        )
        currency = clean_catalog_text(self.currency, 3)
        if re.fullmatch(r"[A-Z]{3}", currency) is None:
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        object.__setattr__(self, "currency", currency)
        if type(self.price_minor) is not int or not 0 <= self.price_minor <= 9_000_000_000_000:
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        category_values = ("digital", "home", "daily", "other")
        if self.category is not None and self.category not in category_values:
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        if self.specifications is not None:
            object.__setattr__(
                self, "specifications", normalize_catalog_specifications(self.specifications),
            )


@dataclass(frozen=True, slots=True)
class CatalogScope:
    tenant_id: UUID
    customer_id: UUID
    actor_subject: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.tenant_id, UUID)
            or not isinstance(self.customer_id, UUID)
            or not isinstance(self.actor_subject, str)
            or not 1 <= len(self.actor_subject) <= 256
            or not self.actor_subject.strip()
            or any(unicodedata.category(c).startswith("C") for c in self.actor_subject)
        ):
            raise CatalogManagementError("FORBIDDEN")


@dataclass(frozen=True, slots=True)
class CatalogCommand:
    operation: CatalogOperation
    client_request_id: UUID
    trace_id: UUID
    product_id: UUID | None = None
    expected_version: int | None = None
    sku: str | None = None
    content: ProductContent | None = None

    def __post_init__(self) -> None:
        invalid = not isinstance(self.client_request_id, UUID) or not isinstance(
            self.trace_id, UUID
        )
        if self.operation == "create":
            invalid = invalid or self.product_id is not None or self.expected_version is not None
            invalid = invalid or self.sku is None or not isinstance(self.content, ProductContent)
            if self.sku is not None:
                object.__setattr__(self, "sku", clean_catalog_text(self.sku, 64))
        else:
            invalid = invalid or not isinstance(self.product_id, UUID) or self.sku is not None
            invalid = invalid or type(self.expected_version) is not int
            invalid = invalid or not 1 <= (self.expected_version or 0) <= 9_000_000_000_000
            invalid = invalid or self.operation not in {"update", "publish", "unpublish", "archive"}
            if self.operation == "update":
                invalid = invalid or not isinstance(self.content, ProductContent)
            else:
                invalid = invalid or self.content is not None
        if invalid:
            raise CatalogManagementError("INVALID_CATALOG_INPUT")


@dataclass(frozen=True, slots=True)
class CatalogProductView:
    product_id: UUID
    sku: str
    name: str
    description: str
    price_minor: int
    currency: str
    status: CatalogStatus
    version: int
    draft_revision: int
    published_revision: int | None
    has_unpublished_changes: bool
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    images: tuple[ProductImageReference, ...] = ()
    category: ProductCategory = "other"
    specifications: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CatalogMutationResult:
    product: CatalogProductView
    operation: CatalogOperation
    client_request_id: UUID
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class CatalogRemovalResult:
    product_id: UUID
    client_request_id: UUID
    version: int
    deleted: bool = True
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class CatalogProductPage:
    items: tuple[CatalogProductView, ...]
    has_more: bool
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class CatalogAuditEvent:
    event_id: UUID
    product_id: UUID
    operation: CatalogOperation
    actor_subject: str
    client_request_id: UUID
    trace_id: UUID
    version: int
    before: CatalogProductView | None
    after: CatalogProductView
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class CatalogAuditPage:
    items: tuple[CatalogAuditEvent, ...]
    has_more: bool
    next_cursor: str | None


def validate_catalog_page(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 50:
        raise CatalogManagementError("INVALID_CATALOG_INPUT")


@dataclass(frozen=True, slots=True)
class CatalogCursor:
    occurred_at: datetime
    item_id: UUID


def encode_catalog_cursor(
    scope: CatalogScope,
    position: CatalogCursor,
    product_id: UUID | None = None,
) -> str:
    value = {
        "v": 1,
        "kind": "audit" if product_id else "products",
        "tenant": str(scope.tenant_id),
        "product": str(product_id) if product_id else None,
        "at": position.occurred_at.isoformat(),
        "id": str(position.item_id),
    }
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode()


def decode_catalog_cursor(
    scope: CatalogScope,
    cursor: str | None,
    product_id: UUID | None = None,
) -> CatalogCursor | None:
    if cursor is None:
        return None
    failure = False
    try:
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 512:
            raise ValueError
        value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(value, dict) or set(value) != {
            "v",
            "kind",
            "tenant",
            "product",
            "at",
            "id",
        }:
            raise ValueError
        if value["v"] != 1 or value["kind"] != ("audit" if product_id else "products"):
            raise ValueError
        if value["tenant"] != str(scope.tenant_id):
            raise ValueError
        if value["product"] != (str(product_id) if product_id else None):
            raise ValueError
        if not isinstance(value["at"], str) or not isinstance(value["id"], str):
            raise ValueError
        occurred_at = datetime.fromisoformat(value["at"])
        if occurred_at.tzinfo is None:
            raise ValueError
        return CatalogCursor(occurred_at, UUID(value["id"]))
    except (ValueError, TypeError, binascii.Error):
        failure = True
    if failure:
        raise CatalogManagementError("INVALID_CATALOG_INPUT")
    return None
