"""Human investigation records, separate from immutable channel or money facts."""

import unicodedata
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, field_validator

from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope
from ecommerce_agent.commerce.reconciliations import ReconciliationEntry

type ReviewState = Literal["unreviewed", "in_progress", "recorded"]
type ReviewAction = Literal["begin", "record", "reopen", "note"]
type ReviewFilter = Literal["attention", "recorded", "all"]
type ReviewFailure = Literal[
    "BILL_REVIEW_CONFLICT",
    "BILL_REVIEW_INVALID",
    "BILL_REVIEW_CAPACITY",
    "BILL_REVIEW_STORAGE_UNAVAILABLE",
]


class ReviewError(Exception):
    def __init__(self, code: ReviewFailure) -> None:
        self.code = code
        super().__init__("Review operation could not be completed.")


def transition(state: ReviewState, action: ReviewAction) -> ReviewState:
    changes: dict[tuple[ReviewState, ReviewAction], ReviewState] = {
        ("unreviewed", "begin"): "in_progress",
        ("in_progress", "record"): "recorded",
        ("recorded", "reopen"): "in_progress",
        ("in_progress", "note"): "in_progress",
        ("recorded", "note"): "recorded",
    }
    result = changes.get((state, action))
    if result is None:
        raise ReviewError("BILL_REVIEW_INVALID")
    return result


class SubmitReview(PurchaseModel):
    client_request_id: UUID
    expected_version: int = Field(strict=True, ge=0, le=100)
    action: ReviewAction
    note: str = Field(strict=True, min_length=1, max_length=500, repr=False)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str) -> str:
        if any(unicodedata.category(char).startswith("C") for char in value):
            raise ValueError("Invalid review note")
        result = " ".join(value.split())
        if not result:
            raise ValueError("Invalid review note")
        return result


class ReviewView(PurchaseModel):
    case_id: UUID | None
    state: ReviewState
    version: int = Field(ge=0, le=100)
    created_at: datetime | None
    updated_at: datetime | None


class ReviewItem(PurchaseModel):
    reconciliation_id: UUID
    bill_date: date
    entry: ReconciliationEntry
    review: ReviewView


class ReviewEvent(PurchaseModel):
    version: int = Field(ge=1, le=100)
    client_request_id: UUID
    action: ReviewAction
    before_state: ReviewState
    after_state: ReviewState
    note: str = Field(repr=False)
    actor_subject: str
    created_at: datetime


class ReviewEventPage(PurchaseModel):
    items: tuple[ReviewEvent, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: int | None


class ReviewDetail(PurchaseModel):
    item: ReviewItem
    events: tuple[ReviewEvent, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: int | None


class ReviewReceipt(PurchaseModel):
    event: ReviewEvent
    current: ReviewDetail
    replayed: bool


class ReviewQueue(PurchaseModel):
    items: tuple[ReviewItem, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: str | None


class ReconciliationReviewRepository(Protocol):
    async def queue(
        self, who: PurchaseScope, state: ReviewFilter = "attention", cursor: str | None = None
    ) -> ReviewQueue: ...
    async def detail(self, who: PurchaseScope, report_id: UUID, ordinal: int) -> ReviewDetail: ...
    async def events(
        self, who: PurchaseScope, report_id: UUID, ordinal: int, cursor: int | None = None
    ) -> ReviewEventPage: ...
    async def act(
        self, who: PurchaseScope, report_id: UUID, ordinal: int, input: SubmitReview, trace_id: UUID
    ) -> ReviewReceipt: ...
    async def recover(self, who: PurchaseScope, request_id: UUID) -> ReviewReceipt: ...
