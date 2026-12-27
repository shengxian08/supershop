from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.reconciliation_reviews import (
    ReviewAction,
    ReviewError,
    ReviewState,
    SubmitReview,
    transition,
)


@pytest.mark.parametrize(
    "state,action,expected",
    [
        ("unreviewed", "begin", "in_progress"),
        ("in_progress", "record", "recorded"),
        ("recorded", "reopen", "in_progress"),
        ("recorded", "note", "recorded"),
        ("in_progress", "note", "in_progress"),
    ],
)
def test_explicit_review_transitions(
    state: ReviewState, action: ReviewAction, expected: ReviewState
) -> None:
    assert transition(state, action) == expected


@pytest.mark.parametrize(
    "state,action",
    [
        ("unreviewed", "record"),
        ("unreviewed", "note"),
        ("recorded", "begin"),
        ("in_progress", "reopen"),
        ("recorded", "record"),
    ],
)
def test_review_state_does_not_silently_accept_wrong_action(
    state: ReviewState, action: ReviewAction
) -> None:
    with pytest.raises(ReviewError) as error:
        transition(state, action)
    assert error.value.code == "BILL_REVIEW_INVALID"


def test_review_input_is_strict_and_normalizes_only_allowed_text() -> None:
    valid = dict(
        client_request_id=str(uuid4()), expected_version=0, action="begin", note=" 核对  原单 "
    )
    assert SubmitReview.model_validate(valid).note == "核对 原单"
    for change in (
        {"expected_version": True},
        {"note": "x\nprivate"},
        {"note": " "},
        {"note": "x" * 501},
        {"amount_minor": 1},
        {"action": "mark_paid"},
    ):
        with pytest.raises(ValidationError):
            SubmitReview.model_validate(valid | change)
