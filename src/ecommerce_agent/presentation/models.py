"""Neutral, allowlisted UI snapshot contract; contains no execution metadata."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from ecommerce_agent.commerce.shopping import ProductSpecifications
from ecommerce_agent.modules.catalog.management import ProductImageReference
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock

MAX_PRESENTATION_BYTES = 32768


class DisplayModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class ProductData(DisplayModel):
    product_id: UUID
    sku: str
    name: str
    price_minor: int = Field(strict=True)
    currency: str
    specifications: ProductSpecifications = Field(default_factory=ProductSpecifications)
    available: int | None = Field(default=None, strict=True, ge=0)
    observed_at: AwareDatetime | None = None
    images: tuple[ProductImageReference, ...] | None = Field(default=None, max_length=8)

    @field_validator("images")
    @classmethod
    def primary_photo(
        cls, value: tuple[ProductImageReference, ...] | None,
    ) -> tuple[ProductImageReference, ...] | None:
        # Legacy snapshots lack metadata; known cards only need the primary photo.
        return value[:1] if value is not None else None


class ProductDetailData(ProductData):
    description: str


class ProductSearchData(DisplayModel):
    items: tuple[ProductData, ...]
    has_more: bool
    next_offset: int | None
    display_mode: Literal["search", "recommendation"] = "search"


type OrderState = Literal[
    "pending_payment",
    "paid",
    "processing",
    "shipped",
    "delivered",
    "cancelled",
    "refund_pending",
    "refunded",
]


class OrderItemData(DisplayModel):
    line_no: int
    sku_snapshot: str
    product_name_snapshot: str
    quantity: int
    unit_price_minor: int = Field(strict=True)


class OrderDetailData(DisplayModel):
    order_no: str
    status: OrderState
    created_at: AwareDatetime
    currency: str | None
    total_amount_minor: int | None = Field(strict=True)
    items: tuple[OrderItemData, ...]
    items_has_more: bool


class ShipmentEventData(DisplayModel):
    description: str
    occurred_at: AwareDatetime
    location: str | None = None


class ShipmentData(DisplayModel):
    carrier: str
    tracking_number: str
    status: Literal["label_created", "in_transit", "out_for_delivery", "delivered", "exception"]
    latest_event: ShipmentEventData | None = None
    estimated_delivery_at: AwareDatetime | None = None


class OrderStatusData(DisplayModel):
    order_no: str
    status: OrderState
    shipment: ShipmentData | None


class ProductSearchBlock(DisplayModel):
    kind: Literal["product_search"] = "product_search"
    data: ProductSearchData


class ProductDetailBlock(DisplayModel):
    kind: Literal["product_detail"] = "product_detail"
    data: ProductDetailData


class ProductComparisonData(DisplayModel):
    items: tuple[ProductData, ...] = Field(max_length=10)
    has_more: bool = False
    observed_at: AwareDatetime


class ProductComparisonBlock(DisplayModel):
    kind: Literal["product_comparison"] = "product_comparison"
    data: ProductComparisonData


class QuoteLineData(DisplayModel):
    product: ProductData
    quantity: int = Field(strict=True, ge=1, le=1000)
    subtotal_minor: int = Field(strict=True, ge=0)
    stock_sufficient: bool = Field(strict=True)


class PurchaseQuoteData(DisplayModel):
    lines: tuple[QuoteLineData, ...] = Field(min_length=1, max_length=20)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    subtotal_minor: int = Field(strict=True, ge=0)
    stock_sufficient: bool = Field(strict=True)
    observed_at: AwareDatetime
    shipping_minor: None = None
    discount_minor: None = None
    total_minor: None = None
    reserved: Literal[False] = False
    requires_revalidation: Literal[True] = True

    @model_validator(mode="after")
    def consistent_amounts(self) -> "PurchaseQuoteData":
        if (
            any(
                line.product.currency != self.currency
                or line.subtotal_minor != line.product.price_minor * line.quantity
                for line in self.lines
            )
            or sum(line.subtotal_minor for line in self.lines) != self.subtotal_minor
            or self.stock_sufficient != all(line.stock_sufficient for line in self.lines)
        ):
            raise ValueError("Quote amounts or stock disagree")
        return self


class PurchaseQuoteBlock(DisplayModel):
    kind: Literal["purchase_quote"] = "purchase_quote"
    data: PurchaseQuoteData


class CustomerOrderProductData(DisplayModel):
    product_id: UUID
    name: str = Field(strict=True, min_length=1, max_length=200)


class CustomerOrderData(DisplayModel):
    order_id: UUID
    order_no: str = Field(min_length=1, max_length=64)
    status: OrderState
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    total_amount_minor: int = Field(strict=True, ge=0)
    created_at: AwareDatetime
    item_names: tuple[str, ...] = Field(default=(), max_length=6)
    item_products: tuple[CustomerOrderProductData, ...] | None = Field(default=None, max_length=6)


class CustomerOrdersData(DisplayModel):
    items: tuple[CustomerOrderData, ...] = Field(max_length=8)
    has_more: bool
    next_cursor: str | None
    observed_at: AwareDatetime
    intent: Literal["order_lookup", "tracking", "aftersale_request"] = "order_lookup"


class CustomerOrdersBlock(DisplayModel):
    kind: Literal["customer_orders"] = "customer_orders"
    data: CustomerOrdersData


class OrderDetailBlock(DisplayModel):
    kind: Literal["order_detail"] = "order_detail"
    data: OrderDetailData


class OrderStatusBlock(DisplayModel):
    kind: Literal["order_status"] = "order_status"
    data: OrderStatusData


class CartLineData(DisplayModel):
    product_id: UUID
    sku: str
    name: str
    quantity: int = Field(strict=True, ge=1, le=99)
    unit_price_minor: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    line_total_minor: int = Field(strict=True, ge=0, le=891_000_000_000_000)
    available_quantity: int = Field(strict=True, ge=0)
    purchasable: bool = Field(strict=True)


class CartData(DisplayModel):
    cart_version: int = Field(strict=True, ge=0)
    item_count: int = Field(strict=True, ge=0, le=50)
    items: tuple[CartLineData, ...] = Field(max_length=10)
    currency: str | None = Field(pattern=r"^[A-Z]{3}$")
    total_amount_minor: int | None = Field(strict=True, ge=0, le=9_000_000_000_000)
    has_more: bool = Field(strict=True)
    next_offset: int | None = Field(strict=True, ge=1, le=49)


class CartBlock(DisplayModel):
    kind: Literal["cart"] = "cart"
    data: CartData


class PortfolioPurchaseData(DisplayModel):
    order_id: UUID
    order_no: str
    status: OrderState
    product_id: UUID
    quantity: int = Field(strict=True, ge=1, le=5)
    total_amount_minor: int = Field(strict=True, ge=1, le=200_000)
    currency: Literal["CNY"]


class PortfolioPurchaseBlock(DisplayModel):
    kind: Literal["portfolio_purchase"] = "portfolio_purchase"
    data: PortfolioPurchaseData


type PresentationBlock = Annotated[
    ProductSearchBlock
    | ProductDetailBlock
    | OrderDetailBlock
    | OrderStatusBlock
    | CartBlock
    | PortfolioPurchaseBlock
    | TaskOutcomeBlock
    | ProductComparisonBlock
    | PurchaseQuoteBlock
    | CustomerOrdersBlock,
    Field(discriminator="kind"),
]


class Presentation(DisplayModel):
    version: Literal[1] = 1
    blocks: tuple[PresentationBlock, ...]
    truncated: bool = False

    @model_validator(mode="after")
    def bounded_snapshot(self) -> "Presentation":
        if len(self.model_dump_json().encode("utf-8")) > MAX_PRESENTATION_BYTES:
            raise ValueError("Presentation exceeds the allowed size")
        return self
