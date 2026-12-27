"""Merchant-published policy evidence and immutable customer application proposals."""

from datetime import datetime
from typing import Literal, Protocol, Self
from uuid import UUID

from pydantic import Field, model_validator

from ecommerce_agent.commerce.aftersales import AfterSaleReceipt
from ecommerce_agent.commerce.purchasing import PurchaseModel
from ecommerce_agent.security.actor import ActorContext


class PolicyPublication(PurchaseModel):
    policy_key: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    title: str = Field(strict=True, min_length=1, max_length=200)
    source: str = Field(strict=True, min_length=1, max_length=500)
    text: str = Field(strict=True, min_length=1, max_length=10000)
    effective_from: datetime
    effective_until: datetime | None = None
    applicability: Literal["requests_submitted_in_period"] = "requests_submitted_in_period"

    @model_validator(mode="after")
    def valid_period(self) -> Self:
        if self.effective_from.tzinfo is None or (
            self.effective_until is not None
            and (self.effective_until.tzinfo is None or self.effective_until <= self.effective_from)
        ):
            raise ValueError("Policy periods must be aware and ordered")
        return self


class PolicyEvidence(PolicyPublication):
    id: UUID
    version: int = Field(ge=1)
    published_at: datetime
    published: bool


class PolicySearch(PurchaseModel):
    query: str = Field(strict=True, min_length=1, max_length=500)
    policy_key: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    limit: int = Field(default=5, strict=True, ge=1, le=10)


class PolicyResults(PurchaseModel):
    items: tuple[PolicyEvidence, ...]
    observed_at: datetime


class AfterSaleContextInput(PurchaseModel):
    order_id: UUID | None = None
    order_no: str | None = Field(default=None, strict=True, min_length=1, max_length=64)

    @model_validator(mode="after")
    def one_reference(self) -> Self:
        if (self.order_id is None) == (self.order_no is None):
            raise ValueError("Exactly one order reference is required")
        return self


class AfterSaleContext(PurchaseModel):
    order_id: UUID
    order_no: str
    status: str
    currency: str
    total_amount_minor: int
    cases: tuple[dict[str, str | int], ...]
    observed_at: datetime
    historical_policy_applicability: Literal["requires_review"] = "requires_review"


class PrepareAfterSale(PurchaseModel):
    order_id: UUID
    reason: str = Field(strict=True, min_length=1, max_length=500)
    policy_ids: tuple[UUID, ...] = Field(default=(), max_length=10)


class AfterSaleProposal(PurchaseModel):
    proposal_id: UUID
    client_request_id: UUID
    content_version: Literal[1] = 1
    input: PrepareAfterSale
    snapshot: AfterSaleContext
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["pending", "confirmed", "rejected", "expired"]
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None = None
    result: AfterSaleReceipt | None = None
    requires_explicit_confirmation: bool


class ConfirmAfterSale(PurchaseModel):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_version: Literal[1] = 1


class PolicyAgentService(Protocol):
    async def publish(self, actor: ActorContext, input: PolicyPublication) -> PolicyEvidence: ...
    async def search(self, actor: ActorContext, input: PolicySearch) -> PolicyResults: ...
    async def get(self, actor: ActorContext, policy_id: UUID) -> PolicyEvidence: ...


class AfterSaleAgentService(Protocol):
    def configure_provider(self, key: str | None) -> None: ...
    async def context(
        self, actor: ActorContext, input: AfterSaleContextInput
    ) -> AfterSaleContext: ...
    async def prepare(
        self,
        actor: ActorContext,
        input: PrepareAfterSale,
        request_id: UUID,
        trace_id: UUID,
        *,
        source_run_id: UUID | None = None,
    ) -> AfterSaleProposal: ...
    async def get(self, actor: ActorContext, proposal_id: UUID) -> AfterSaleProposal: ...
    async def confirm(
        self,
        actor: ActorContext,
        proposal_id: UUID,
        digest: str,
        expected_version: int,
        trace_id: UUID,
    ) -> AfterSaleProposal: ...
    async def reject(self, actor: ActorContext, proposal_id: UUID) -> AfterSaleProposal: ...
