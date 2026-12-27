"""Safe, manager-authorized status lookup; it never queues or settles a refund."""

from collections.abc import Mapping
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, ValidationError, model_validator

from ecommerce_agent.commerce.aftersales import CaseState, RefundError, RefundState
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseModel
from ecommerce_agent.commerce.refund_reviews import ManagedRefundLookupService
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class ManagedRefundInput(PurchaseModel):
    refund_id: UUID | None = Field(...)
    order_no: str | None = Field(..., strict=True, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="after")
    def one_identifier(self) -> Self:
        if (self.refund_id is None) == (self.order_no is None):
            raise ValueError("Provide exactly one refund identifier")
        return self


class ManagedRefundSummary(PurchaseModel):
    refund_id: UUID
    case_id: UUID
    order_no: str
    amount_minor: int
    currency: Literal["CNY"]
    state: RefundState
    case_status: CaseState
    order_status: str
    submitted: bool
    recovery_available: bool
    requires_confirmation: bool


class GetManagedRefundTool:
    def __init__(self, service: ManagedRefundLookupService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="get_managed_refund",
            description=(
                "Read the current tenant's original refund facts for an authenticated manager. "
                "Provide exactly one refund_id or order_no and null for the other. "
                "Return only amount, refund/case state, submitted status and whether the existing "
                "case recovery form is available. Approval, review, queued and processing are not "
                "refund success. Recovery always requires explicit confirmation in that form; "
                "this read-only tool cannot approve, submit, resume or mark a refund successful."
            ),
            input_schema=to_json_object(ManagedRefundInput.model_json_schema()),
            read_only=True,
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> ManagedRefundSummary:
        try:
            input = ManagedRefundInput.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        try:
            detail = await self._service.read(
                context.actor,
                refund_id=input.refund_id,
                order_no=input.order_no,
            )
        except (PurchaseError, RefundError) as error:
            raise ToolRejectedError(code=error.code, message="当前退款记录暂时无法读取。") from None
        refund = detail.refund
        available = (
            refund.state == "review"
            and refund.case_status == "review"
            and refund.order_status == "refund_pending"
            and refund.provider_matches
        )
        return ManagedRefundSummary(
            refund_id=refund.refund_id,
            case_id=refund.case_id,
            order_no=refund.order_no,
            amount_minor=refund.amount_minor,
            currency=refund.currency,
            state=refund.state,
            case_status=refund.case_status,
            order_status=refund.order_status,
            submitted=refund.submitted,
            recovery_available=available,
            requires_confirmation=available,
        )
