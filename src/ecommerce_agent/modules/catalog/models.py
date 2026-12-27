from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime

from ecommerce_agent.commerce.shopping import ProductSpecifications
from ecommerce_agent.modules.catalog.management import ProductImageReference


@dataclass(frozen=True, slots=True)
class ProductSearchItemView:
    product_id: UUID
    sku: str
    name: str
    price_minor: int
    currency: str
    images: tuple[ProductImageReference, ...] = ()


@dataclass(frozen=True, slots=True)
class ProductSearchView:
    items: tuple[ProductSearchItemView, ...]
    has_more: bool
    next_offset: int | None


@dataclass(frozen=True, slots=True)
class ProductDetailView:
    product_id: UUID
    sku: str
    name: str
    description: str
    price_minor: int
    currency: str
    specifications: ProductSpecifications = field(default_factory=ProductSpecifications)
    available: int | None = None
    observed_at: Annotated[datetime, AwareDatetime] | None = None
    images: tuple[ProductImageReference, ...] = ()
