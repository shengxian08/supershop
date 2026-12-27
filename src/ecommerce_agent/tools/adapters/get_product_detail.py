from collections.abc import Mapping

from pydantic import ValidationError

from ecommerce_agent.modules.catalog.errors import ProductNotFoundError
from ecommerce_agent.modules.catalog.queries import CatalogQueryService, GetProductDetailQuery
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from ecommerce_agent.tools.schemas.catalog import (
    GetProductDetailArguments,
    GetProductDetailOutput,
)


class GetProductDetailTool:
    def __init__(self, service: CatalogQueryService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="get_product_detail",
            description="Get one active catalog product available to the authenticated tenant.",
            input_schema=to_json_object(GetProductDetailArguments.model_json_schema()),
            read_only=True,
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> GetProductDetailOutput:
        try:
            parsed = GetProductDetailArguments.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        try:
            view = await self._service.get_product_detail(
                actor=context.actor,
                query=GetProductDetailQuery(product_id=parsed.product_id),
            )
        except ProductNotFoundError as error:
            raise ToolRejectedError(
                code=error.code,
                message=str(error),
                retryable=False,
            ) from None
        return GetProductDetailOutput.from_view(view)
