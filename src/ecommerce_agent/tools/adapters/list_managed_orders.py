from collections.abc import Mapping

from pydantic import Field, ValidationError

from ecommerce_agent.commerce.fulfillment import FulfillmentService, MerchantOrderPage
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel, scope
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class ManagedOrdersInput(PurchaseModel):
    dispatchable_only: bool = Field(default=False, strict=True)
    cursor: str | None = Field(
        ...,
        pattern=r"^[01]:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
    )


class ListManagedOrdersTool:
    def __init__(self, service: FulfillmentService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        schema = ManagedOrdersInput.model_json_schema()
        # Model-facing schemas stay strict; historical direct callers may omit
        # the new option and retain the unfiltered behavior.
        schema["required"] = list(schema["properties"])
        return ToolDefinition(
            name="list_managed_orders",
            description=(
                "List up to 20 paid or fulfilled order summaries for the authenticated manager. "
                "Use cursor=null initially and returned next_cursor for more pages. "
                "Set dispatchable_only=true for paid orders currently eligible to dispatch. "
                "Use the actual order_id for dispatch proposals; never invent identifiers. "
                "Ask the user when the order is ambiguous. No customer address is returned."
            ),
            input_schema=to_json_object(schema),
            read_only=True,
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> MerchantOrderPage:
        try:
            input = ManagedOrdersInput.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        try:
            if input.dispatchable_only:
                return await self._service.repository.orders(
                    scope(context.actor),
                    input.cursor,
                    dispatchable_only=True,
                )
            return await self._service.repository.orders(scope(context.actor), input.cursor)
        except PurchaseError as error:
            raise ToolRejectedError(
                code=error.code, message="Managed orders are not available.", retryable=False
            ) from None
