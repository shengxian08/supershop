import hashlib
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID, uuid5

from pydantic import ValidationError

from ecommerce_agent.commerce.dispatch_proposals import (
    DispatchProposalInput,
    DispatchProposalService,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class ProposedDispatchOutput(PurchaseModel):
    proposal_id: UUID
    status: str
    order_no: str
    expires_at: datetime
    requires_explicit_confirmation: bool


class ProposeOrderDispatchTool:
    def __init__(self, service: DispatchProposalService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="propose_order_dispatch",
            description=(
                "Prepare a dispatch proposal for the authenticated manager's paid order. "
                "First identify the actual order_id with list_managed_orders. "
                "Carrier and tracking_number must come from the user; never invent them. "
                "This only saves a proposal and does not dispatch. Ask the merchant to review "
                "the order, carrier and tracking number in Agent pending actions > Order dispatch. "
                "There is no confirmation tool; chat text cannot authorize execution."
            ),
            input_schema=to_json_object(DispatchProposalInput.model_json_schema()),
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> ProposedDispatchOutput:
        try:
            input = DispatchProposalInput.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        if context.run_id is None or context.trace_id is None:
            raise ToolRejectedError(
                code="PROPOSAL_CONTEXT_REQUIRED",
                message="A verified run is required.",
                retryable=False,
            )
        try:
            proposal = await self._service.propose(
                actor=context.actor,
                trace_id=context.trace_id,
                source_run_id=context.operation_run_id or context.run_id,
                client_request_id=uuid5(
                    context.operation_run_id or context.run_id,
                    "dispatch-proposal:"
                    + hashlib.sha256(input.model_dump_json().encode()).hexdigest(),
                ),
                input=input,
            )
        except PurchaseError as error:
            raise ToolRejectedError(
                code=error.code,
                message="The dispatch proposal could not be created.",
                retryable=False,
            ) from None
        return ProposedDispatchOutput(
            proposal_id=proposal.proposal_id,
            status=proposal.status,
            order_no=proposal.order.order_no,
            expires_at=proposal.expires_at,
            requires_explicit_confirmation=proposal.status == "pending",
        )
