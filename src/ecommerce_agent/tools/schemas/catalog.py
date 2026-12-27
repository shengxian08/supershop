from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ecommerce_agent.commerce.shopping import ProductSpecifications
from ecommerce_agent.modules.catalog.management import ProductImageReference
from ecommerce_agent.modules.catalog.models import ProductDetailView, ProductSearchView


class SearchProductsArguments(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    query: str = Field(strict=True, min_length=1, max_length=100)
    limit: int = Field(strict=True, ge=1, le=20)
    offset: int = Field(strict=True, ge=0, le=1_000)


class GetProductDetailArguments(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: UUID


class ProductSearchItemOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: UUID
    sku: str
    name: str
    price_minor: int
    currency: str
    images: tuple[ProductImageReference, ...] = Field(default=(), max_length=8)


class SearchProductsOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    items: tuple[ProductSearchItemOutput, ...]
    has_more: bool
    next_offset: int | None

    @classmethod
    def from_view(cls, view: ProductSearchView) -> "SearchProductsOutput":
        return cls(
            items=tuple(
                ProductSearchItemOutput(
                    product_id=item.product_id,
                    sku=item.sku,
                    name=item.name,
                    price_minor=item.price_minor,
                    currency=item.currency,
                    images=item.images,
                )
                for item in view.items
            ),
            has_more=view.has_more,
            next_offset=view.next_offset,
        )


class GetProductDetailOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: UUID
    sku: str
    name: str
    description: str
    price_minor: int
    currency: str
    specifications: ProductSpecifications = Field(default_factory=ProductSpecifications)
    available: int | None = Field(default=None, strict=True, ge=0)
    observed_at: AwareDatetime | None = None
    images: tuple[ProductImageReference, ...] = Field(default=(), max_length=8)

    @classmethod
    def from_view(cls, view: ProductDetailView) -> "GetProductDetailOutput":
        return cls(
            product_id=view.product_id,
            sku=view.sku,
            name=view.name,
            description=view.description,
            price_minor=view.price_minor,
            currency=view.currency,
            specifications=view.specifications,
            available=view.available,
            observed_at=view.observed_at,
            images=view.images,
        )
