"""Immutable dispatch proposals carry no permission to execute themselves."""

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID, uuid5

from pydantic import Field, field_validator

from ecommerce_agent.commerce.fulfillment import DispatchInput, FulfillmentView
from ecommerce_agent.commerce.purchasing import (
    PurchaseError,
    PurchaseLine,
    PurchaseModel,
    PurchaseScope,
    scope,
)
from ecommerce_agent.security.actor import ActorContext


class DispatchProposalInput(PurchaseModel):
    order_id: UUID
    carrier: str = Field(strict=True, min_length=1, max_length=100)
    tracking_number: str = Field(strict=True, pattern=r"^[A-Za-z0-9-]{1,100}$")

    @field_validator("carrier")
    @classmethod
    def carrier_text(cls, value: str) -> str:
        return DispatchInput(
            client_request_id=UUID(int=0), carrier=value, tracking_number="X"
        ).carrier


class DispatchProposalOrder(PurchaseModel):
    order_id: UUID
    order_no: str
    status: Literal["paid"]
    currency: str
    total_amount_minor: int
    items: tuple[PurchaseLine, ...] = Field(max_length=50)
    created_at: datetime


class DispatchProposal(PurchaseModel):
    proposal_id: UUID
    client_request_id: UUID
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    input: DispatchProposalInput
    order: DispatchProposalOrder
    status: Literal["pending", "applied", "rejected", "expired", "stale"]
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None
    result: FulfillmentView | None


class DispatchBatchInput(PurchaseModel):
    order_ids: tuple[UUID, ...] = Field(min_length=1, max_length=8)
    carrier: str = Field(strict=True, min_length=1, max_length=100)
    revision: int = Field(strict=True, ge=1)

    @field_validator("carrier")
    @classmethod
    def carrier_text(cls, value: str) -> str:
        return DispatchProposalInput.carrier_text(value)

    @field_validator("order_ids")
    @classmethod
    def unique_orders(cls, value: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Duplicate orders")
        return value


class PreparedDispatchItem(PurchaseModel):
    order_id: UUID
    status: Literal["prepared", "failed", "unknown"]
    proposal: DispatchProposal | None
    error_code: str | None


class PreparedDispatchBatch(PurchaseModel):
    items: tuple[PreparedDispatchItem, ...] = Field(min_length=1, max_length=8)


class ConfirmDispatchItem(PurchaseModel):
    proposal_id: UUID
    digest: str = Field(strict=True, pattern="^[0-9a-f]{64}$")


class ConfirmDispatchBatchInput(PurchaseModel):
    items: tuple[ConfirmDispatchItem, ...] = Field(min_length=1, max_length=8)

    @field_validator("items")
    @classmethod
    def unique_proposals(
        cls, value: tuple[ConfirmDispatchItem, ...]
    ) -> tuple[ConfirmDispatchItem, ...]:
        if len({item.proposal_id for item in value}) != len(value):
            raise ValueError("Duplicate proposals")
        return value


class ConfirmedDispatchItem(PurchaseModel):
    proposal_id: UUID
    status: Literal["applied", "failed", "unknown"]
    proposal: DispatchProposal | None
    error_code: str | None


class ConfirmedDispatchBatch(PurchaseModel):
    items: tuple[ConfirmedDispatchItem, ...] = Field(min_length=1, max_length=8)
    applied_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    unknown_count: int = Field(ge=0)


def dispatch_batch_request_id(workflow_id: UUID, order_id: UUID, revision: int) -> UUID:
    return uuid5(workflow_id, f"dispatch-batch:{order_id}:revision:{revision}")


class DispatchProposalRepository(Protocol):
    async def preflight(self, who: PurchaseScope, proposal_ids: tuple[UUID, ...]) -> None: ...
    async def preflight_orders(self, who: PurchaseScope, order_ids: tuple[UUID, ...]) -> None: ...
    async def propose_synthetic(
        self,
        who: PurchaseScope,
        request_id: UUID,
        trace_id: UUID,
        *,
        order_id: UUID,
        carrier: str,
        revision: int,
        source_run_id: UUID,
    ) -> DispatchProposal: ...
    async def propose(
        self,
        who: PurchaseScope,
        request_id: UUID,
        trace_id: UUID,
        input: DispatchProposalInput,
        *,
        source_run_id: UUID | None = None,
    ) -> DispatchProposal: ...
    async def get(self, who: PurchaseScope, proposal_id: UUID) -> DispatchProposal: ...
    async def list(self, who: PurchaseScope) -> tuple[DispatchProposal, ...]: ...
    async def confirm(
        self, who: PurchaseScope, proposal_id: UUID, digest: str
    ) -> DispatchProposal: ...
    async def reject(self, who: PurchaseScope, proposal_id: UUID) -> DispatchProposal: ...


class DispatchProposalService:
    def __init__(self, repository: DispatchProposalRepository) -> None:
        self._repository = repository

    async def propose(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        input: DispatchProposalInput,
        source_run_id: UUID | None = None,
    ) -> DispatchProposal:
        return await self._repository.propose(
            scope(actor), client_request_id, trace_id, input, source_run_id=source_run_id
        )

    async def get(self, *, actor: ActorContext, proposal_id: UUID) -> DispatchProposal:
        return await self._repository.get(scope(actor), proposal_id)

    async def list(self, *, actor: ActorContext) -> tuple[DispatchProposal, ...]:
        return await self._repository.list(scope(actor))

    async def confirm(
        self, *, actor: ActorContext, proposal_id: UUID, digest: str
    ) -> DispatchProposal:
        return await self._repository.confirm(scope(actor), proposal_id, digest)

    async def reject(self, *, actor: ActorContext, proposal_id: UUID) -> DispatchProposal:
        return await self._repository.reject(scope(actor), proposal_id)

    async def propose_batch(
        self,
        *,
        actor: ActorContext,
        trace_id: UUID,
        workflow_id: UUID,
        input: DispatchBatchInput,
    ) -> PreparedDispatchBatch:
        input = DispatchBatchInput.model_validate(input.model_dump())
        who = scope(actor)
        await self._repository.preflight_orders(who, input.order_ids)
        items = []
        for order_id in input.order_ids:
            try:
                proposal = await self._repository.propose_synthetic(
                    who,
                    dispatch_batch_request_id(workflow_id, order_id, input.revision),
                    trace_id,
                    order_id=order_id,
                    carrier=input.carrier,
                    revision=input.revision,
                    source_run_id=workflow_id,
                )
                items.append(
                    PreparedDispatchItem(
                        order_id=order_id,
                        status="prepared"
                        if proposal.status in {"pending", "applied"}
                        else "failed",
                        proposal=proposal,
                        error_code=None
                        if proposal.status in {"pending", "applied"}
                        else "ORDER_STATE_CONFLICT",
                    )
                )
            except PurchaseError as error:
                if error.code in {"PURCHASE_FORBIDDEN", "PURCHASE_NOT_FOUND"}:
                    raise
                items.append(
                    PreparedDispatchItem(
                        order_id=order_id,
                        status="unknown"
                        if error.code == "PURCHASE_STORAGE_UNAVAILABLE"
                        else "failed",
                        proposal=None,
                        error_code=error.code,
                    )
                )
        return PreparedDispatchBatch(items=tuple(items))

    async def confirm_batch(
        self,
        *,
        actor: ActorContext,
        input: ConfirmDispatchBatchInput,
    ) -> ConfirmedDispatchBatch:
        input = ConfirmDispatchBatchInput.model_validate(input.model_dump())
        who = scope(actor)
        await self._repository.preflight(who, tuple(i.proposal_id for i in input.items))
        items = []
        for item in input.items:
            try:
                proposal = await self._repository.confirm(who, item.proposal_id, item.digest)
                applied = proposal.status == "applied"
                # Never turn an inconsistent response into a verified success.
                if applied and (
                    proposal.proposal_id != item.proposal_id
                    or proposal.digest != item.digest
                    or proposal.result is None
                    or proposal.result.shipment is None
                    or proposal.result.order_id != proposal.input.order_id
                    or proposal.result.shipment.carrier != proposal.input.carrier
                    or proposal.result.shipment.tracking_number != proposal.input.tracking_number
                ):
                    raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
                items.append(
                    ConfirmedDispatchItem(
                        proposal_id=item.proposal_id,
                        status="applied" if applied else "failed",
                        proposal=proposal,
                        error_code=None if applied else "ORDER_STATE_CONFLICT",
                    )
                )
            except PurchaseError as error:
                if error.code in {"PURCHASE_FORBIDDEN", "PURCHASE_NOT_FOUND"}:
                    raise
                items.append(
                    ConfirmedDispatchItem(
                        proposal_id=item.proposal_id,
                        status="unknown"
                        if error.code == "PURCHASE_STORAGE_UNAVAILABLE"
                        else "failed",
                        proposal=None,
                        error_code=error.code,
                    )
                )
        return ConfirmedDispatchBatch(
            items=tuple(items),
            applied_count=sum(i.status == "applied" for i in items),
            failed_count=sum(i.status == "failed" for i in items),
            unknown_count=sum(i.status == "unknown" for i in items),
        )
