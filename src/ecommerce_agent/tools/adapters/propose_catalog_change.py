from collections.abc import Mapping
from datetime import datetime
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ecommerce_agent.commerce.proposals import (
    CatalogProposalInput,
    CatalogProposalService,
    ProposalContent,
    ProposalError,
)
from ecommerce_agent.modules.catalog.management import CatalogManagementError, ProductCategory
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class ProposedToolContent(ProposalContent):
    category: ProductCategory | None = Field(...)


class ProposedToolInput(CatalogProposalInput):
    """Strict function calling requires all properties, with explicit nullable values."""

    product_id: UUID | None = Field(...)
    expected_version: int | None = Field(..., strict=True, ge=1, le=9_000_000_000_000)
    sku: str | None = Field(..., strict=True, min_length=1, max_length=64)
    content: ProposedToolContent | None = Field(..., repr=False)


class ProposedChangeOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    proposal_id: UUID
    status: str
    operation: str
    expires_at: datetime
    requires_explicit_confirmation: bool = True


class ProposeCatalogChangeTool:
    def __init__(self, service: CatalogProposalService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="propose_catalog_change",
            description=(
                "Propose a catalog change for the authenticated merchant. This only creates an "
                "immutable pending proposal; it does NOT change products or publish anything. "
                "Use the exact current managed product ID/version and complete content/images. "
                "Ask the user to review and confirm in the proposal panel. "
                "There is no confirmation tool."
            ),
            input_schema=to_json_object(ProposedToolInput.model_json_schema()),
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> ProposedChangeOutput:
        candidate = arguments
        if arguments.get("operation") == "update" and isinstance(arguments.get("sku"), str):
            # SKU cannot change in an update. Ignore a model's copied read-only SKU.
            candidate = {**arguments, "sku": None}
        try:
            input = ProposedToolInput.model_validate(candidate)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        if context.run_id is None or context.trace_id is None:
            raise ToolRejectedError(
                code="PROPOSAL_CONTEXT_REQUIRED",
                message="A verified run is required.",
                retryable=False,
            )
        try:
            result = await self._service.propose(
                actor=context.actor,
                client_request_id=uuid5(
                    context.operation_run_id or context.run_id,
                    "catalog-proposal:" + input.fingerprint(),
                ),
                trace_id=context.trace_id,
                source_run_id=context.operation_run_id or context.run_id,
                input=input,
            )
        except (CatalogManagementError, ProposalError) as error:
            raise ToolRejectedError(
                code=error.code,
                message="The catalog proposal could not be created.",
                retryable=False,
            ) from None
        return ProposedChangeOutput(
            proposal_id=result.proposal_id,
            status=result.status,
            operation=result.input.operation,
            expires_at=result.expires_at,
            requires_explicit_confirmation=result.status == "pending",
        )
