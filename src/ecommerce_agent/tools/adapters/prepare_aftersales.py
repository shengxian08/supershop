from collections.abc import Mapping
from uuid import uuid5

from pydantic import ValidationError

from ecommerce_agent.commerce.agent_aftersales import (
    AfterSaleAgentService,
    AfterSaleProposal,
    PrepareAfterSale,
)
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class PrepareAfterSaleTool:
    def __init__(self, service: AfterSaleAgentService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="prepare_aftersales_request",
            description=(
                "Save an immutable whole-order aftersale APPLICATION PROPOSAL. "
                "Read current order and published policy first. "
                "Missing or historical policy applicability requires human review. "
                "This tool cannot submit an application, approve, inspect a return or refund. "
                "The customer must independently confirm the exact saved proposal."
            ),
            input_schema=to_json_object(PrepareAfterSale.model_json_schema()),
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> AfterSaleProposal:
        try:
            input = PrepareAfterSale.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        if context.trace_id is None:
            raise ToolRejectedError(
                code="INVALID_PURCHASE", message="A trusted correlation is required."
            )
        request_id = uuid5(
            context.operation_run_id or context.run_id or context.trace_id,
            "aftersale-proposal:" + input.model_dump_json()
        )
        try:
            return await self._service.prepare(
                context.actor, input, request_id, context.trace_id,
                source_run_id=context.operation_run_id or context.run_id,
            )
        except PurchaseError as error:
            raise ToolRejectedError(
                code=error.code, message="After-sale proposal could not be prepared."
            ) from None
