from collections.abc import Mapping

from pydantic import ValidationError

from ecommerce_agent.commerce.purchasing import PurchaseError, PurchasingService, scope
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from ecommerce_agent.tools.schemas.cart import GetCartArguments, GetCartOutput


class GetCartTool:
    def __init__(self, service: PurchasingService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="get_cart",
            description=(
                "Read the authenticated customer's current shopping cart, without changing it. "
                "Use offset=0 and limit=10 initially; use next_offset for more items. "
                "Each call reads current data, so pages may change between queries. "
                "item_count and total_amount_minor describe the whole cart, not only this page. "
                "Prices are estimates; null totals cannot be combined across currencies. "
                "Availability is not a stock reservation. This tool cannot add items, "
                "place orders or pay. Use actual product identifiers for follow-up queries."
            ),
            input_schema=to_json_object(GetCartArguments.model_json_schema()),
            read_only=True,
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> GetCartOutput:
        try:
            page = GetCartArguments.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        try:
            cart = await self._service.repository.cart(scope(context.actor))
        except PurchaseError as error:
            raise ToolRejectedError(
                code=error.code, message="Shopping cart is not available.", retryable=False
            ) from None
        return GetCartOutput.from_cart(cart, page)
