"""Customer cart proposals authorize nothing until explicitly confirmed in the application."""

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field

from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope, scope
from ecommerce_agent.security.actor import ActorContext


class CartProposalInput(PurchaseModel):
    product_id: UUID
    quantity: int = Field(strict=True, ge=0, le=99)


class CartProposalProduct(PurchaseModel):
    product_id: UUID
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    unit_price_minor: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    purchasable: bool


class CartProposalSnapshot(PurchaseModel):
    product: CartProposalProduct
    cart_version: int = Field(strict=True, ge=0)
    before_quantity: int = Field(strict=True, ge=0, le=99)
    available_quantity: int = Field(strict=True, ge=0)


class CartProposalResult(PurchaseModel):
    product_id: UUID
    quantity: int = Field(strict=True, ge=0, le=99)
    cart_version: int = Field(strict=True, ge=1)


class CartProposal(PurchaseModel):
    proposal_id: UUID
    client_request_id: UUID
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    input: CartProposalInput
    snapshot: CartProposalSnapshot
    status: Literal["pending", "applied", "rejected", "expired", "stale"]
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None
    result: CartProposalResult | None


class ClearExpiredCartProposalsResult(PurchaseModel):
    cleared_count: int = Field(strict=True, ge=0)


class ExpiredCartProposalSummary(PurchaseModel):
    expired_count: int = Field(strict=True, ge=0)
    cutoff: datetime


class CartProposalRepository(Protocol):
    async def propose(
        self, who: PurchaseScope, request_id: UUID, trace_id: UUID, input: CartProposalInput,
        *, source_run_id: UUID | None = None,
    ) -> CartProposal: ...
    async def get(self, who: PurchaseScope, proposal_id: UUID) -> CartProposal: ...
    async def list(self, who: PurchaseScope) -> tuple[CartProposal, ...]: ...
    async def confirm(self, who: PurchaseScope, proposal_id: UUID, digest: str) -> CartProposal: ...
    async def reject(self, who: PurchaseScope, proposal_id: UUID) -> CartProposal: ...
    async def expired_summary(self, who: PurchaseScope) -> ExpiredCartProposalSummary: ...
    async def clear_expired(
        self, who: PurchaseScope, expired_before: datetime | None = None,
    ) -> ClearExpiredCartProposalsResult: ...


class CartProposalService:
    def __init__(self, repository: CartProposalRepository) -> None:
        self._repository = repository

    async def propose(
        self, *, actor: ActorContext, client_request_id: UUID, trace_id: UUID,
        input: CartProposalInput, source_run_id: UUID | None = None,
    ) -> CartProposal:
        return await self._repository.propose(
            scope(actor), client_request_id, trace_id, input, source_run_id=source_run_id,
        )

    async def get(self, *, actor: ActorContext, proposal_id: UUID) -> CartProposal:
        return await self._repository.get(scope(actor), proposal_id)

    async def list(self, *, actor: ActorContext) -> tuple[CartProposal, ...]:
        return await self._repository.list(scope(actor))

    async def confirm(self, *, actor: ActorContext, proposal_id: UUID, digest: str) -> CartProposal:
        return await self._repository.confirm(scope(actor), proposal_id, digest)

    async def reject(self, *, actor: ActorContext, proposal_id: UUID) -> CartProposal:
        return await self._repository.reject(scope(actor), proposal_id)

    async def expired_summary(self, *, actor: ActorContext) -> ExpiredCartProposalSummary:
        return await self._repository.expired_summary(scope(actor))

    async def clear_expired(
        self, *, actor: ActorContext, expired_before: datetime | None = None,
    ) -> ClearExpiredCartProposalsResult:
        return await self._repository.clear_expired(scope(actor), expired_before)
