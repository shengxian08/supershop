"""Strict task tool adapter; authentication remains an application service concern."""

from collections.abc import Awaitable, Callable, Mapping

from pydantic import BaseModel, ValidationError

from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class TaskQueryTool[T: BaseModel]:
    def __init__(
        self,
        name: str,
        description: str,
        schema: type[T],
        operation: Callable[[ActorContext, T], Awaitable[BaseModel]],
        *,
        read_only: bool = True,
    ) -> None:
        self._definition = ToolDefinition(
            name=name,
            description=description,
            input_schema=to_json_object(schema.model_json_schema()),
            read_only=read_only,
        )
        self._schema, self._operation = schema, operation

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        try:
            parsed = self._schema.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        try:
            return await self._operation(context.actor, parsed)
        except PurchaseError as error:
            raise ToolRejectedError(
                code=error.code, message="The authorized task operation could not be completed."
            ) from None
