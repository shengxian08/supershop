"""Exact tenant order facts for current managers, without customer private fields."""

from collections.abc import Mapping
from typing import Self
from uuid import UUID

from pydantic import Field, ValidationError, model_validator

from ecommerce_agent.commerce.fulfillment import FulfillmentService
from ecommerce_agent.commerce.fulfillment import ManagedOrderFacts as ManagedOrderOutput
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError

__all__ = ["GetManagedOrderTool", "ManagedOrderInput", "ManagedOrderOutput"]


class ManagedOrderInput(PurchaseModel):
    order_id: UUID | None = None
    order_no: str | None = Field(default=None, strict=True, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="after")
    def one_identity(self) -> Self:
        if (self.order_id is None) == (self.order_no is None):
            raise ValueError("Provide exactly one order identity")
        return self


class GetManagedOrderTool:
    def __init__(self, service: FulfillmentService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="get_managed_order",
            description=(
                "Read one exact current-tenant order for the authenticated manager. Provide "
                "exactly one order_id or literal order_no; the unused identifier may be omitted "
                "or null. Never select a first list row as a substitute for the requested order. "
                "Return recorded order state, currency, amount, up to 20 item facts with "
                "items_has_more, and the latest recorded shipment status/carrier/tracking. "
                "No customer address, phone, customer identity or payment transaction is returned. "
                "This lookup cannot dispatch, approve, pay or confirm an operation."
            ),
            input_schema=to_json_object(ManagedOrderInput.model_json_schema()),
            read_only=True,
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> ManagedOrderOutput:
        try:
            input = ManagedOrderInput.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        try:
            return await self._service.managed_order(
                context.actor,
                order_id=input.order_id,
                order_no=input.order_no,
            )
        except PurchaseError as error:
            raise ToolRejectedError(
                code=error.code, message="The managed order is not available."
            ) from None
