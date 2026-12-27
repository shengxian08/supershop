"""Durable image job contracts contain no vendor client, database or raw file paths."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, Self
from uuid import UUID

from pydantic import Field, model_validator

from ecommerce_agent.media.assets import AssetScope, AssetTicket, BlobKey
from ecommerce_agent.media.contracts import ImageGenerateRequest, ImageResult, ImageUsage

type JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "interrupted"]


class ImageJobInput(ImageGenerateRequest):
    prompt: str = Field(repr=False, strict=True, min_length=1, max_length=4000)
    operation: Literal["generate", "edit"] = "generate"
    input_asset_ids: tuple[UUID, ...] = Field(default=(), max_length=4)

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        if (
            (self.operation == "generate" and self.input_asset_ids)
            or (self.operation == "edit" and not self.input_asset_ids)
            or len(set(self.input_asset_ids)) != len(self.input_asset_ids)
        ):
            raise ValueError("Invalid image job references")
        return self


@dataclass(frozen=True, slots=True)
class ImageJobView:
    job_id: UUID
    client_request_id: UUID
    status: JobStatus
    model: str
    input: ImageJobInput = field(repr=False)
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    output_asset_id: UUID | None
    error_code: str | None
    usage: ImageUsage | None
    provider_request_id: str | None
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class ImageJobClaim:
    job: ImageJobView
    scope: AssetScope = field(repr=False)
    output: BlobKey = field(repr=False)
    input_assets: tuple[AssetTicket, ...] = field(repr=False)


class ImageJobRepository(Protocol):
    async def submit(
        self, scope: AssetScope, request_id: UUID, trace_id: UUID, input: ImageJobInput, model: str
    ) -> ImageJobView: ...
    async def get(self, scope: AssetScope, job_id: UUID) -> ImageJobView: ...
    async def list(self, scope: AssetScope, *, limit: int = 20) -> tuple[ImageJobView, ...]: ...
    async def cancel(self, scope: AssetScope, job_id: UUID) -> ImageJobView: ...
    async def claim(self, model: str) -> ImageJobClaim | None: ...
    async def running(self, claim: ImageJobClaim) -> bool: ...
    async def finish(self, claim: ImageJobClaim, result: ImageResult) -> ImageJobView: ...
    async def fail(
        self,
        claim: ImageJobClaim,
        code: str,
        request_id: str | None = None,
        usage: ImageUsage | None = None,
    ) -> None: ...
    async def expire(self) -> int: ...


class ImageResultVerifier(Protocol):
    async def verify(self, result: ImageResult, request: ImageJobInput) -> None: ...
