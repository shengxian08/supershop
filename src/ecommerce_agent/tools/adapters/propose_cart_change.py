from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid5

from pydantic import ValidationError

from ecommerce_agent.commerce.cart_proposals import CartProposalInput, CartProposalService
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class ProposedCartOutput(PurchaseModel):
    proposal_id: UUID
    status: Literal["pending", "applied", "rejected", "expired", "stale"]
    product_id: UUID
    quantity: int
    expires_at: datetime
    requires_explicit_confirmation: bool


class ProposeCartChangeTool:
    def __init__(self, service: CartProposalService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="propose_cart_change",
            description=(
                "Prepare a proposal to set one product's TOTAL cart quantity (0-99). Zero removes "
                "it. Read get_cart and product tools first; use a real product_id and clarify "
                "ambiguous product/quantity requests. For 'add two more', read the existing "
                "quantity and propose the resulting total, never guess. This only saves a "
                "proposal; it does not change the cart or reserve stock. The user must review "
                "and explicitly confirm in the application. Conversation text is never "
                "confirmation. This cart proposal tool does not perform checkout or payment; "
                "describe other capabilities only when their tools are supplied separately."
            ),
            input_schema=to_json_object(CartProposalInput.model_json_schema()),
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue],
    ) -> ProposedCartOutput:
        try:
            input = CartProposalInput.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        if context.run_id is None or context.trace_id is None:
            raise ToolRejectedError(
                code="INVALID_PURCHASE", message="A persisted run is required.", retryable=False,
            )
        source_run_id = context.operation_run_id or context.run_id
        request = uuid5(source_run_id, "cart-proposal:" + input.model_dump_json())
        try:
            proposal = await self._service.propose(
                actor=context.actor, client_request_id=request, trace_id=context.trace_id,
                input=input, source_run_id=source_run_id,
            )
        except PurchaseError as error:
            raise ToolRejectedError(
                code=error.code, message="Cart proposal could not be prepared.", retryable=False,
            ) from None
        return ProposedCartOutput(
            proposal_id=proposal.proposal_id, status=proposal.status, product_id=input.product_id,
            quantity=input.quantity, expires_at=proposal.expires_at,
            requires_explicit_confirmation=proposal.status == "pending",
        )
