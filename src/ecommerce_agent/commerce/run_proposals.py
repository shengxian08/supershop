"""Owned run references, without model text or business review snapshots."""

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field

from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope

type ProposalKind = Literal["catalog", "image", "dispatch", "cart", "aftersale"]


class RunProposalReference(PurchaseModel):
    kind: ProposalKind
    proposal_id: UUID
    status: Literal["pending", "applied", "accepted", "rejected", "expired", "stale", "confirmed"]
    created_at: datetime
    expires_at: datetime


class RunProposalPage(PurchaseModel):
    access_role: Literal["catalog_editor", "catalog_manager"] | None = None
    version: Literal[1] = 1
    run_id: UUID
    items: tuple[RunProposalReference, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: str | None


class RunProposalReader(Protocol):
    async def read(
        self, who: PurchaseScope, run_id: UUID, cursor: str | None = None
    ) -> RunProposalPage: ...
