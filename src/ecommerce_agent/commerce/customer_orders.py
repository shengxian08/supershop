"""Bounded public order summaries using the buying identity's existing scope."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchasingRepository, scope
from ecommerce_agent.security.actor import ActorContext


class CustomerOrdersQuery(PurchaseModel):
    cursor: UUID | Annotated[str, Field(
        strict=True, pattern=(r"^[012]:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
                              r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
    )] | None = None
    limit: int = Field(default=5, strict=True, ge=1, le=8)


class CustomerOrderProduct(PurchaseModel):
    product_id: UUID
    name: str = Field(strict=True, min_length=1, max_length=200)


class CustomerOrderSummary(PurchaseModel):
    order_id: UUID
    order_no: str = Field(strict=True, min_length=1, max_length=64)
    status: str = Field(strict=True, min_length=1, max_length=32)
    currency: str = Field(strict=True, pattern=r"^[A-Z]{3}$")
    total_amount_minor: int = Field(strict=True, ge=0)
    created_at: AwareDatetime
    item_names: tuple[Annotated[str, Field(strict=True, min_length=1, max_length=200)], ...] = (
        Field(max_length=6)
    )
    item_products: tuple[CustomerOrderProduct, ...] | None = Field(default=None, max_length=6)


class CustomerOrders(PurchaseModel):
    items: tuple[CustomerOrderSummary, ...] = Field(max_length=8)
    has_more: bool = Field(strict=True)
    next_cursor: str | None = Field(default=None, strict=True, max_length=38)
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def consistent_pagination(self) -> Self:
        expected_cursor = str(self.items[-1].order_id) if self.has_more and self.items else None
        cursor = self.next_cursor
        if cursor and len(cursor) == 38 and cursor[0] in "012" and cursor[1] == ":":
            cursor = cursor[2:]
        if cursor != expected_cursor or (self.has_more and not self.items):
            raise ValueError("Invalid customer-order pagination")
        return self


class CustomerOrderService:
    def __init__(
        self,
        repository: PurchasingRepository,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = repository
        self.clock = clock if clock is not None else lambda: datetime.now(UTC)

    async def read(self, actor: ActorContext, input: CustomerOrdersQuery) -> CustomerOrders:
        page = await self.repository.orders(scope(actor), input.cursor)
        shown = page.items[: input.limit]
        items = tuple(
            CustomerOrderSummary(
                order_id=order.order_id,
                order_no=order.order_no,
                status=order.status,
                currency=order.currency,
                total_amount_minor=order.total_amount_minor,
                created_at=order.created_at,
                item_names=tuple(item.name for item in order.items[:6]),
                item_products=tuple(
                    CustomerOrderProduct(product_id=item.product_id, name=item.name)
                    for item in order.items[:6]
                ),
            )
            for order in shown
        )
        has_more = len(page.items) > len(shown) or page.has_more
        return CustomerOrders(
            items=items,
            has_more=has_more,
            next_cursor=page.cursor_for(shown[-1]) if has_more and shown else None,
            observed_at=self.clock(),
        )
