"""Published catalog pages with query- and tenant-bound keyset cursors."""

import base64
import binascii
import hashlib
import json
import unicodedata
from dataclasses import dataclass, field
from uuid import UUID

from ecommerce_agent.commerce.shopping import ProductSpecifications
from ecommerce_agent.modules.catalog.management import (
    CatalogManagementError,
    ProductCategory,
    ProductImageReference,
)


@dataclass(frozen=True, slots=True)
class StorefrontItem:
    product_id: UUID
    sku: str
    name: str
    price_minor: int
    currency: str
    images: tuple[ProductImageReference, ...] = ()
    category: ProductCategory = "other"


@dataclass(frozen=True, slots=True)
class StorefrontDetail(StorefrontItem):
    description: str = ""
    specifications: ProductSpecifications = field(default_factory=ProductSpecifications)


@dataclass(frozen=True, slots=True)
class StorefrontCursor:
    sku: str
    product_id: UUID


@dataclass(frozen=True, slots=True)
class StorefrontPage:
    items: tuple[StorefrontItem, ...]
    has_more: bool
    next_cursor: str | None


def normalize_search(query: str) -> str:
    if (
        not isinstance(query, str) or len(query) > 200
        or any(unicodedata.category(c).startswith("C") for c in query)
    ):
        raise CatalogManagementError("INVALID_CATALOG_INPUT")
    return query.strip()


def _query_hash(query: str) -> str:
    return hashlib.sha256(query.encode("utf-8")).hexdigest()


def encode_storefront_cursor(
    tenant_id: UUID, query: str, position: StorefrontCursor,
    category: ProductCategory | None = None,
) -> str:
    payload = {
        "v": 2, "kind": "storefront", "tenant": str(tenant_id), "query": _query_hash(query),
        "category": category, "sku": position.sku, "id": str(position.product_id),
    }
    return base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")


def decode_storefront_cursor(
    tenant_id: UUID, query: str, cursor: str | None,
    category: ProductCategory | None = None,
) -> StorefrontCursor | None:
    if cursor is None:
        return None
    try:
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048:
            raise ValueError
        value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        version = value.get("v") if isinstance(value, dict) else None
        expected_keys = {"v", "kind", "tenant", "query", "sku", "id"}
        if version == 2:
            expected_keys.add("category")
        if (
            not isinstance(value, dict)
            or set(value) != expected_keys
            or type(version) is not int or version not in (1, 2)
            or (version == 1 and category is not None)
            or (version == 2 and value["category"] != category)
            or value["kind"] != "storefront" or value["tenant"] != str(tenant_id)
            or value["query"] != _query_hash(query)
            or not isinstance(value["sku"], str) or not 1 <= len(value["sku"]) <= 64
            or any(unicodedata.category(c).startswith("C") for c in value["sku"])
            or not isinstance(value["id"], str)
        ):
            raise ValueError
        return StorefrontCursor(value["sku"], UUID(value["id"]))
    except (ValueError, TypeError, binascii.Error, RecursionError):
        pass
    raise CatalogManagementError("INVALID_CATALOG_INPUT")
