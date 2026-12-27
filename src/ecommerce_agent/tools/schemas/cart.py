from pydantic import Field

from ecommerce_agent.commerce.purchasing import CartLine, CartView, PurchaseModel


class GetCartArguments(PurchaseModel):
    offset: int = Field(strict=True, ge=0, le=50)
    limit: int = Field(strict=True, ge=1, le=10)


class GetCartOutput(PurchaseModel):
    cart_version: int = Field(strict=True, ge=0)
    item_count: int = Field(strict=True, ge=0, le=50)
    items: tuple[CartLine, ...] = Field(max_length=10)
    currency: str | None
    total_amount_minor: int | None = Field(strict=True, ge=0, le=9_000_000_000_000)
    has_more: bool
    next_offset: int | None

    @classmethod
    def from_cart(cls, cart: CartView, page: GetCartArguments) -> "GetCartOutput":
        items = cart.items[page.offset:page.offset + page.limit]
        next_offset = page.offset + len(items)
        has_more = next_offset < len(cart.items)
        return cls(
            cart_version=cart.version, item_count=len(cart.items), items=items,
            currency=cart.currency, total_amount_minor=cart.total_amount_minor,
            has_more=has_more, next_offset=next_offset if has_more else None,
        )
