"""A narrowly scoped customer purchase command for the isolated portfolio Demo."""
# ruff: noqa: RUF001

from collections.abc import Mapping
from typing import Protocol, cast
from uuid import UUID

from pydantic import Field, ValidationError

from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel, PurchaseOrder
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolContext,
    ToolDefinition,
    to_json_object,
)
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError

_INVALID_REASONS = {
    "intent": ("PURCHASE_INTENT_INVALID", "购买未完成：还需要确认你要购买哪件商品。"),
    "quantity": (
        "PURCHASE_QUANTITY_MISMATCH",
        "购买未完成：请确认购买数量，演示购买支持 1 到 5 件。",
    ),
    "product": (
        "PURCHASE_PRODUCT_MISMATCH",
        "购买未完成：还不能确定你指的是哪件商品，请选择商品或告诉我名称。",
    ),
    "amount": (
        "PURCHASE_AMOUNT_LIMIT",
        "购买未完成：演示购买仅支持人民币，订单金额须大于 0 且不超过 2000 元。",
    ),
}
_FAILURE_MESSAGES = {
    "STOCK_INSUFFICIENT": "购买未完成：商品库存不足，请减少数量或选择其他商品。",
    "PRODUCT_UNAVAILABLE": "购买未完成：商品已下架或不可购买，请重新查询商品。",
    "PURCHASE_FORBIDDEN": "购买未完成：需要有效的顾客购买请求，已取消或结束的请求不能下单。",
    "PURCHASE_CONFLICT": "购买未完成：同一请求的商品或数量已改变，请先核查原订单。",
    "PURCHASE_CAPACITY": "购买未完成：待付款订单已达到演示上限，请先处理已有订单。",
    "PURCHASE_STORAGE_UNAVAILABLE": "暂时无法确认购买结果，请先核查原请求的订单，避免重复购买。",
}


class BuyNowInput(PurchaseModel):
    product_id: UUID
    quantity: int = Field(strict=True, ge=1, le=5)


class BuyNowOutput(PurchaseModel):
    order_id: UUID
    order_no: str
    status: str
    product_id: UUID
    quantity: int
    total_amount_minor: int
    currency: str


class BuyNowRepository(Protocol):
    async def buy(
        self, actor: ActorContext, product_id: UUID, quantity: int,
        run_id: UUID, trace_id: UUID, *, operation_run_id: UUID | None = None,
    ) -> PurchaseOrder: ...


class LegacyBuyNowRepository(Protocol):
    async def buy(
        self, actor: ActorContext, product_id: UUID, quantity: int,
        run_id: UUID, trace_id: UUID,
    ) -> PurchaseOrder: ...


class PortfolioBuyNowTool:
    def __init__(self, repository: BuyNowRepository | LegacyBuyNowRepository) -> None:
        self._repository = repository

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="portfolio_buy_now",
            description=(
                "Portfolio Demo synthetic customer only. Create one independent single-product "
                "order and schedule automatic synthetic payment. Call only after an explicit "
                "customer purchase instruction and a current product detail or search that "
                "identifies exactly one active product. 'Buy this item' can reference the latest "
                "successful single-product detail in this session; do not substitute a previous "
                "recommendation or stale selection. A short quantity confirmation can continue "
                "an unfinished purchase but cannot repeat a completed one. Clarify only unresolved "
                "ambiguity, without requiring a SKU or repeated command. Use the observed "
                "product_id and the stated quantity, or 1 if omitted; never invent price, stock, "
                "address or "
                "payment outcome. "
                "The cart is unaffected. This tool is forbidden for merchants."
            ),
            input_schema=to_json_object(BuyNowInput.model_json_schema()),
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue],
    ) -> BuyNowOutput:
        if context.actor != PORTFOLIO_CUSTOMER:
            raise ToolRejectedError(
                code="PURCHASE_FORBIDDEN", message="仅演示顾客身份可使用一键购买。",
                retryable=False,
            )
        try:
            input = BuyNowInput.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        if context.run_id is None or context.trace_id is None:
            raise ToolRejectedError(
                code="INVALID_PURCHASE", message="购买未完成：需要已保存的购买请求。",
                retryable=False,
            )
        try:
            repository = cast(BuyNowRepository, self._repository)
            if context.operation_run_id is None:
                order = await repository.buy(
                    context.actor, input.product_id, input.quantity,
                    context.run_id, context.trace_id,
                )
            else:
                order = await repository.buy(
                    context.actor, input.product_id, input.quantity,
                    context.run_id, context.trace_id, operation_run_id=context.operation_run_id,
                )
        except PurchaseError as error:
            code: str = error.code
            message = _FAILURE_MESSAGES.get(code, "购买未完成，请核对商品和数量。")
            if code == "INVALID_PURCHASE" and error.reason is not None:
                code, message = _INVALID_REASONS[error.reason]
            raise ToolRejectedError(
                code=code, message=message,
                retryable=False,
            ) from None
        return BuyNowOutput(
            order_id=order.order_id,
            order_no=order.order_no,
            status=order.status,
            product_id=input.product_id,
            quantity=input.quantity,
            total_amount_minor=order.total_amount_minor,
            currency=order.currency,
        )
