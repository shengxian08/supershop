from collections.abc import Mapping

from pydantic import ValidationError

from ecommerce_agent.modules.ordering.errors import OrderNotFoundError
from ecommerce_agent.modules.ordering.queries import GetOrderStatusQuery, OrderQueryService
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolContext,
    ToolDefinition,
    to_json_object,
)
from ecommerce_agent.tools.errors import (
    ToolArgumentValidationError,
    ToolRejectedError,
)
from ecommerce_agent.tools.schemas.order_status import (
    GetOrderStatusArguments,
    GetOrderStatusOutput,
)


class GetOrderStatusTool:
    def __init__(self, service: OrderQueryService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="get_order_status",
            description="Get the current order and shipment status for the authenticated customer.",
            input_schema=to_json_object(GetOrderStatusArguments.model_json_schema()),
            read_only=True,
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> GetOrderStatusOutput:
        try:
            parsed = GetOrderStatusArguments.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        try:
            view = await self._service.get_order_status(
                actor=context.actor,
                query=GetOrderStatusQuery(order_no=parsed.order_no),
            )
        except OrderNotFoundError as error:
            raise ToolRejectedError(
                code=error.code,
                message=str(error),
                retryable=False,
            ) from None
        return GetOrderStatusOutput.from_view(view)
