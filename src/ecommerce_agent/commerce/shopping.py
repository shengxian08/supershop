"""Published product facts and deterministic, nonbinding merchandise subtotals."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, ValidationError, field_validator, model_validator

from ecommerce_agent.commerce.purchasing import PurchaseModel, clean
from ecommerce_agent.modules.catalog.management import ProductImageReference

MAX_MONEY_MINOR = 9_000_000_000_000
type Category = Literal["digital", "home", "daily", "other"]
type ProductType = Literal[
    "headphones", "speaker", "keyboard", "charger", "lamp", "cushion", "vase",
    "table", "cup", "umbrella", "bag", "diffuser", "other",
]
type WearingStyle = Literal["over_ear", "on_ear", "in_ear"]
type UseCase = Literal["commute", "office", "sport", "travel", "home", "gaming"]
type ProductSort = Literal["recommended", "price_asc", "price_desc", "weight_asc", "battery_desc"]
type ExcludeTerm = Annotated[str, Field(strict=True, min_length=1, max_length=50)]
type QueryTerm = Annotated[str, Field(strict=True, min_length=1, max_length=100)]


class ProductSpecifications(PurchaseModel):
    """Published specifications; missing values remain unknown rather than inferred."""

    product_type: ProductType | None = None
    wearing_style: WearingStyle | None = None
    weight_g: int | None = Field(default=None, strict=True, ge=1, le=100_000)
    battery_hours: int | None = Field(default=None, strict=True, ge=0, le=1000)
    noise_cancelling: bool | None = Field(default=None, strict=True)
    use_cases: tuple[UseCase, ...] = Field(default=(), max_length=6)
    material: str | None = Field(default=None, strict=True, min_length=1, max_length=200)
    dimensions: str | None = Field(default=None, strict=True, min_length=1, max_length=200)
    source: str | None = Field(default=None, strict=True, min_length=1, max_length=200)

    @field_validator("source", "material", "dimensions")
    @classmethod
    def source_text(cls, value: str | None) -> str | None:
        return clean(value) if value is not None else None

    @field_validator("use_cases")
    @classmethod
    def distinct_use_cases(cls, value: tuple[UseCase, ...]) -> tuple[UseCase, ...]:
        if len(value) != len(set(value)):
            raise ValueError("Use cases must be distinct")
        return value

    @model_validator(mode="after")
    def meaningful_claims_have_source(self) -> Self:
        values = (
            self.product_type, self.wearing_style, self.weight_g,
            self.battery_hours, self.noise_cancelling,
            self.material, self.dimensions,
        )
        if self.source is None and (any(value is not None for value in values) or self.use_cases):
            raise ValueError("Published specifications require their source")
        return self


def read_published_specifications(values: dict[str, object]) -> ProductSpecifications:
    """Invalid or unsourced legacy JSON is wholly unknown, never partly trusted."""
    try:
        return ProductSpecifications.model_validate(values)
    except ValidationError:
        return ProductSpecifications()


class ProductFilter(PurchaseModel):
    query: str = Field(default="", strict=True, max_length=100)
    query_terms: tuple[QueryTerm, ...] = Field(
        default=(), max_length=4,
        description="Up to four alternative product keywords; combined with query as OR discovery.",
    )
    preferred_use_case: UseCase | None = Field(
        default=None,
        description="Soft relevance preference; unknown specifications remain eligible. "
        "Use use_case only when published suitability is a hard requirement.",
    )
    category: Category | None = None
    min_price_minor: int | None = Field(default=None, strict=True, ge=0, le=MAX_MONEY_MINOR)
    max_price_minor: int | None = Field(default=None, strict=True, ge=0, le=MAX_MONEY_MINOR)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    available_only: bool = Field(default=True, strict=True)
    product_type: ProductType | None = None
    wearing_style: WearingStyle | None = None
    max_weight_g: int | None = Field(default=None, strict=True, ge=1, le=100_000)
    excluded_wearing_styles: tuple[WearingStyle, ...] = Field(default=(), max_length=3)
    min_battery_hours: int | None = Field(default=None, strict=True, ge=0, le=1000)
    noise_cancelling: bool | None = Field(default=None, strict=True)
    use_case: UseCase | None = None
    exclude_terms: tuple[ExcludeTerm, ...] = Field(default=(), max_length=10)
    sort_by: ProductSort = "recommended"
    limit: int = Field(default=10, strict=True, ge=1, le=20)

    @field_validator("query_terms")
    @classmethod
    def discovery_text(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(clean(value) for value in values))

    @field_validator("exclude_terms")
    @classmethod
    def exclusion_text(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(clean(value) for value in values)

    @field_validator("excluded_wearing_styles")
    @classmethod
    def distinct_excluded_styles(cls, values: tuple[WearingStyle, ...]) -> tuple[WearingStyle, ...]:
        if len(values) != len(set(values)):
            raise ValueError("Excluded wearing styles must be distinct")
        return values

    @model_validator(mode="after")
    def range_valid(self) -> Self:
        if (
            self.min_price_minor is not None or self.max_price_minor is not None
        ) and self.currency is None:
            raise ValueError("A price range requires its currency")
        if (
            self.min_price_minor is not None
            and self.max_price_minor is not None
            and self.min_price_minor > self.max_price_minor
        ):
            raise ValueError("Invalid price range")
        return self


class ProductFact(PurchaseModel):
    product_id: UUID
    sku: str
    name: str
    description: str
    category: Category
    price_minor: int = Field(strict=True, ge=0, le=MAX_MONEY_MINOR)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    available: int = Field(strict=True, ge=0)
    product_version: int = Field(strict=True, ge=1)
    published_revision: int | None = Field(ge=1)
    observed_at: datetime
    specifications: ProductSpecifications = Field(default_factory=ProductSpecifications)
    images: tuple[ProductImageReference, ...] = Field(default=(), max_length=8)


def normalize_product_filter(input: ProductFilter) -> ProductFilter:
    """A generic category phrase must not duplicate an explicit hard facet as text."""
    generic_styles: dict[str, WearingStyle] = {
        "入耳式耳机": "in_ear", "头戴式耳机": "over_ear", "贴耳式耳机": "on_ear",
    }
    style = generic_styles.get(input.query.strip())
    if (
        style is not None and input.product_type == "headphones"
        and input.wearing_style == style
    ):
        return input.model_copy(update={"query": "耳机"})
    return input


class ProductFacts(PurchaseModel):
    items: tuple[ProductFact, ...]
    has_more: bool = False
    observed_at: datetime


class CompareProducts(PurchaseModel):
    product_ids: tuple[UUID, ...] = Field(min_length=1, max_length=10)


class PurchasePlanLine(PurchaseModel):
    product_id: UUID
    quantity: int = Field(strict=True, ge=1, le=1000)


class PurchasePlan(PurchaseModel):
    lines: tuple[PurchasePlanLine, ...] = Field(min_length=1, max_length=20)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class QuoteLine(PurchaseModel):
    product: ProductFact
    quantity: int
    subtotal_minor: int
    stock_sufficient: bool


class PurchaseQuote(PurchaseModel):
    lines: tuple[QuoteLine, ...]
    currency: str
    subtotal_minor: int
    stock_sufficient: bool
    observed_at: datetime
    shipping_minor: None = None
    discount_minor: None = None
    total_minor: None = None
    reserved: Literal[False] = False
    requires_revalidation: Literal[True] = True


def calculate_quote(plan: PurchasePlan, products: list[ProductFact]) -> PurchaseQuote:
    quantities: dict[UUID, int] = {}
    for line in plan.lines:
        quantities[line.product_id] = quantities.get(line.product_id, 0) + line.quantity
        if quantities[line.product_id] > 1000:
            raise ValueError("Combined quantity exceeds the limit")
    facts = {p.product_id: p for p in products}
    lines = []
    for product_id, quantity in quantities.items():
        product = facts.get(product_id)
        if product is None or product.currency != plan.currency:
            raise ValueError("Product or currency cannot be verified")
        lines.append(
            QuoteLine(
                product=product,
                quantity=quantity,
                subtotal_minor=quantity * product.price_minor,
                stock_sufficient=product.available >= quantity,
            )
        )
    subtotal = sum(line.subtotal_minor for line in lines)
    if subtotal > MAX_MONEY_MINOR:
        raise ValueError("Amount exceeds the supported range")
    return PurchaseQuote(
        lines=tuple(lines),
        currency=plan.currency,
        subtotal_minor=subtotal,
        stock_sufficient=all(line.stock_sufficient for line in lines),
        observed_at=max(p.observed_at for p in products),
    )
