"""Immutable approval snapshots for separate, potentially billable image tasks."""

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ecommerce_agent.media.assets import AssetScope
from ecommerce_agent.media.jobs import ImageJobInput


class ImageReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)
    asset_id: UUID
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    byte_size: int = Field(strict=True, gt=0, le=10_485_760)
    width: int = Field(strict=True, gt=0)
    height: int = Field(strict=True, gt=0)


class ImageProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    proposal_id: UUID
    client_request_id: UUID
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    model: str = Field(min_length=1, max_length=256)
    input: ImageJobInput = Field(repr=False)
    references: tuple[ImageReference, ...] = Field(max_length=4, repr=False)
    status: Literal["pending", "accepted", "rejected", "expired", "stale"]
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None
    job_id: UUID | None


class ImageProposalRepository(Protocol):
    async def propose(
        self,
        scope: AssetScope,
        request_id: UUID,
        trace_id: UUID,
        input: ImageJobInput,
        model: str,
        *,
        source_run_id: UUID | None = None,
    ) -> ImageProposal: ...
    async def get(self, scope: AssetScope, proposal_id: UUID) -> ImageProposal: ...
    async def list(self, scope: AssetScope) -> tuple[ImageProposal, ...]: ...
    async def confirm(
        self, scope: AssetScope, proposal_id: UUID, digest: str, model: str
    ) -> ImageProposal: ...
    async def reject(self, scope: AssetScope, proposal_id: UUID) -> ImageProposal: ...
