from collections.abc import Mapping

from pydantic import ValidationError

from ecommerce_agent.modules.catalog.queries import CatalogQueryService, SearchProductsQuery
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError
from ecommerce_agent.tools.schemas.catalog import SearchProductsArguments, SearchProductsOutput


class SearchProductsTool:
    def __init__(self, service: CatalogQueryService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="search_products",
            description="Search active catalog products available to the authenticated tenant.",
            input_schema=to_json_object(SearchProductsArguments.model_json_schema()),
            read_only=True,
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> SearchProductsOutput:
        try:
            parsed = SearchProductsArguments.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        view = await self._service.search_products(
            actor=context.actor,
            query=SearchProductsQuery(
                query=parsed.query,
                limit=parsed.limit,
                offset=parsed.offset,
            ),
        )
        return SearchProductsOutput.from_view(view)
