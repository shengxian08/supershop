import hashlib
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ecommerce_agent.commerce.image_proposals import ImageProposalService
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import ImageFormat, ImageSize
from ecommerce_agent.media.jobs import ImageJobInput
from ecommerce_agent.tools.contracts import JsonValue, ToolContext, ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError


class ProposedImageInput(ImageJobInput):
    operation: Literal["generate", "edit"] = Field(...)
    input_asset_ids: tuple[UUID, ...] = Field(..., max_length=4)
    size: ImageSize = Field(...)
    quality: Literal["low", "medium", "high"] = Field(...)
    output_format: ImageFormat = Field(...)
    background: Literal["opaque", "transparent", "auto"] = Field(...)


class ProposedImageOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    proposal_id: UUID
    status: str
    operation: str
    model: str
    expires_at: datetime
    requires_explicit_confirmation: bool


class ProposeImageTaskTool:
    def __init__(self, service: ImageProposalService) -> None:
        self._service = service

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="propose_image_task",
            description=(
                "Propose image generation or editing for the authenticated merchant. "
                "This only saves an immutable proposal; no image model is called or task queued. "
                "For editing use 1-4 real asset IDs from managed product images; never invent IDs. "
                "The server fixes the image model. Show the user the proposal panel to review "
                "the prompt, references, options and possible cost before explicit confirmation. "
                "There is no confirmation tool; chat text cannot authorize execution."
            ),
            input_schema=to_json_object(ProposedImageInput.model_json_schema()),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> ProposedImageOutput:
        try:
            input = ProposedImageInput.model_validate(arguments)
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
                    "image-proposal:"
                    + hashlib.sha256(input.model_dump_json().encode()).hexdigest(),
                ),
                input=input,
            )
        except AssetError as error:
            raise ToolRejectedError(
                code=error.code, message="The image proposal could not be created.", retryable=False
            ) from None
        return ProposedImageOutput(
            proposal_id=proposal.proposal_id,
            status=proposal.status,
            operation=proposal.input.operation,
            model=proposal.model,
            expires_at=proposal.expires_at,
            requires_explicit_confirmation=proposal.status == "pending",
        )
