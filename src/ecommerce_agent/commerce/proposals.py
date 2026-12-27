"""Untrusted proposed content never carries authority to execute a command."""

import hashlib
import json
from datetime import datetime
from typing import Literal, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ecommerce_agent.commerce.application import _scope
from ecommerce_agent.modules.catalog.management import (
    CatalogCommand,
    CatalogManagementError,
    CatalogOperation,
    CatalogProductView,
    CatalogScope,
    ProductCategory,
    ProductContent,
    ProductImageReference,
)
from ecommerce_agent.security.actor import ActorContext


class ProposalError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__("Proposal operation failed")


class ProposalImage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    asset_id: UUID
    alt: str = Field(strict=True, min_length=1, max_length=200)


class ProposalContent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    name: str = Field(strict=True, min_length=1, max_length=200)
    description: str = Field(strict=True, min_length=1, max_length=2000)
    price_minor: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    currency: str = Field(strict=True, pattern="^[A-Z]{3}$")
    images: tuple[ProposalImage, ...] = Field(max_length=8)
    category: ProductCategory | None = None

    def business(self) -> ProductContent:
        return ProductContent(
            self.name,
            self.description,
            self.price_minor,
            self.currency,
            tuple(ProductImageReference(image.asset_id, image.alt) for image in self.images),
            self.category,
        )


class CatalogProposalInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    operation: CatalogOperation
    product_id: UUID | None = None
    expected_version: int | None = Field(default=None, strict=True, ge=1, le=9_000_000_000_000)
    sku: str | None = Field(default=None, strict=True, min_length=1, max_length=64)
    content: ProposalContent | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def validate_command(self) -> Self:
        try:
            self.command(UUID(int=0), UUID(int=0))
        except CatalogManagementError:
            raise ValueError("Invalid proposed command") from None
        if len(self.model_dump_json().encode("utf-8")) > 32768:
            raise ValueError("Proposal is too large")
        return self

    def command(self, request_id: UUID, trace_id: UUID) -> CatalogCommand:
        return CatalogCommand(
            self.operation,
            request_id,
            trace_id,
            self.product_id,
            self.expected_version,
            self.sku,
            self.content.business() if self.content is not None else None,
        )

    def fingerprint(self) -> str:
        raw = json.dumps(
            self.snapshot(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def snapshot(self) -> dict[str, object]:
        payload = self.model_dump(mode="json")
        if self.content is not None and self.content.category is None:
            payload["content"].pop("category")
        return payload


class CatalogProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    proposal_id: UUID
    client_request_id: UUID
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    input: CatalogProposalInput = Field(repr=False)
    before: CatalogProductView | None = Field(repr=False)
    published_before: ProposalContent | None = Field(repr=False)
    status: Literal["pending", "applied", "rejected", "expired", "stale"]
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None
    result: CatalogProductView | None = Field(repr=False)


class CatalogProposalRepository(Protocol):
    async def propose(
        self,
        scope: CatalogScope,
        request_id: UUID,
        trace_id: UUID,
        input: CatalogProposalInput,
        *,
        source_run_id: UUID | None = None,
    ) -> CatalogProposal: ...
    async def get(self, scope: CatalogScope, proposal_id: UUID) -> CatalogProposal: ...
    async def list(self, scope: CatalogScope) -> tuple[CatalogProposal, ...]: ...
    async def confirm(
        self, scope: CatalogScope, proposal_id: UUID, digest: str
    ) -> CatalogProposal: ...
    async def reject(self, scope: CatalogScope, proposal_id: UUID) -> CatalogProposal: ...


class CatalogProposalService:
    def __init__(self, repository: CatalogProposalRepository) -> None:
        self._repository = repository

    async def propose(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        input: CatalogProposalInput,
        source_run_id: UUID | None = None,
    ) -> CatalogProposal:
        return await self._repository.propose(
            _scope(actor), client_request_id, trace_id, input, source_run_id=source_run_id
        )

    async def get(self, *, actor: ActorContext, proposal_id: UUID) -> CatalogProposal:
        return await self._repository.get(_scope(actor), proposal_id)

    async def list(self, *, actor: ActorContext) -> tuple[CatalogProposal, ...]:
        return await self._repository.list(_scope(actor))

    async def confirm(
        self, *, actor: ActorContext, proposal_id: UUID, digest: str
    ) -> CatalogProposal:
        return await self._repository.confirm(_scope(actor), proposal_id, digest)

    async def reject(self, *, actor: ActorContext, proposal_id: UUID) -> CatalogProposal:
        return await self._repository.reject(_scope(actor), proposal_id)
