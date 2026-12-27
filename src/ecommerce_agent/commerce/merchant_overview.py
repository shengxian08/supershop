"""Small, read-only operational counts; never financial totals or customer details."""

from datetime import datetime
from typing import Literal, Protocol

from pydantic import Field

from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope

type AttentionKind = Literal[
    "payment_review", "aftersale_requested", "return_in_transit", "refund_review", "bill_attention"
]
ATTENTION_KINDS: tuple[AttentionKind, ...] = (
    "payment_review",
    "aftersale_requested",
    "return_in_transit",
    "refund_review",
    "bill_attention",
)
COUNT_LIMIT = 1000


class AttentionCount(PurchaseModel):
    kind: AttentionKind
    count: int = Field(strict=True, ge=0, le=COUNT_LIMIT)
    capped: bool


class MerchantOverview(PurchaseModel):
    version: Literal[1] = 1
    snapshot_at: datetime
    buckets: tuple[AttentionCount, ...] = Field(min_length=5, max_length=5)


class MerchantOverviewInput(PurchaseModel):
    pass


class MerchantOverviewReader(Protocol):
    async def read(self, who: PurchaseScope) -> MerchantOverview: ...
