from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ecommerce_agent.modules.ordering.models import OrderStatus, OrderView


class GetOrderArguments(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
    )

    order_no: str = Field(strict=True, min_length=1, max_length=64)


class OrderItemOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    line_no: int
    sku_snapshot: str
    product_name_snapshot: str
    quantity: int
    unit_price_minor: int


class GetOrderOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    order_no: str
    status: OrderStatus
    created_at: AwareDatetime
    currency: str | None
    total_amount_minor: int | None
    items: tuple[OrderItemOutput, ...]
    items_has_more: bool

    @classmethod
    def from_view(cls, view: OrderView) -> "GetOrderOutput":
        return cls(
            order_no=view.order_no,
            status=view.status,
            created_at=view.created_at,
            currency=view.currency,
            total_amount_minor=view.total_amount_minor,
            items=tuple(
                OrderItemOutput(
                    line_no=item.line_no,
                    sku_snapshot=item.sku_snapshot,
                    product_name_snapshot=item.product_name_snapshot,
                    quantity=item.quantity,
                    unit_price_minor=item.unit_price_minor,
                )
                for item in view.items
            ),
            items_has_more=view.items_has_more,
        )
