"""Explicit list-size conditions survive projection without reinterpreting old snapshots."""
from typing import Literal

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from tests.unit.sessions.test_recommendation_memory import snapshot, task_of

type CountMode = Literal["default", "specified", "unlimited"]


def _references(mode: CountMode, count: int | None = None) -> SessionReferences:
    return SessionReferences.model_validate({
        "selected_task": "shopping", "selected_constraints": {"max_price_minor": 40000},
        "recommendation_count_mode": mode, "requested_recommendation_count": count,
    })


def _outcome(**quantity: object) -> Presentation:
    return Presentation(blocks=(TaskOutcomeBlock(data=TaskOutcome.model_validate({
        "task_mode": "shopping", "intent": "revise_recommendation", "outcome": "verified",
        "constraints": {"currency": "CNY", "max_price_minor": 20000}, **quantity,
    })),))


def test_specified_two_survives_an_old_native_outcome_that_only_changes_budget() -> None:
    previous = _references("specified", 2)
    # This is a native historical TaskOutcome, not a dictionary patched with new fields.
    old = _outcome()
    assert "recommendation_count_mode" not in old.model_dump_json()
    projected = project_references(previous, old)
    assert projected.recommendation_count_mode == "specified"
    assert projected.requested_recommendation_count == 2
    assert projected.selected_constraints == {"currency": "CNY", "max_price_minor": 20000}
    assert "requested_recommendation_count" not in (projected.selected_constraints or {})


def test_unlimited_is_retained_by_unrelated_updates_and_absent_presentations() -> None:
    previous = _references("unlimited")
    projected = project_references(previous, _outcome())
    assert projected.recommendation_count_mode == "unlimited"
    assert projected.requested_recommendation_count is None
    assert project_references(projected, None) == projected


@pytest.mark.parametrize("mode", ["default", "unlimited"])
def test_an_explicit_mode_reset_clears_the_previous_specified_number(mode: CountMode) -> None:
    projected = project_references(_references("specified", 2), _outcome(
        recommendation_count_mode=mode,
    ))
    assert projected.recommendation_count_mode == mode
    assert projected.requested_recommendation_count is None
    assert "requested_recommendation_count" not in projected.model_dump(mode="json")


def test_a_new_specified_size_updates_mode_and_number_together() -> None:
    projected = project_references(_references("unlimited"), _outcome(
        recommendation_count_mode="specified", requested_recommendation_count=2,
    ))
    assert projected.recommendation_count_mode == "specified"
    assert projected.requested_recommendation_count == 2


def test_explicit_legacy_none_fields_do_not_erase_a_current_quantity_condition() -> None:
    previous = _references("specified", 2)
    projected = project_references(previous, _outcome(
        recommendation_count_mode=None, requested_recommendation_count=None,
    ))
    assert projected.recommendation_count_mode == "specified"
    assert projected.requested_recommendation_count == 2


def test_only_the_latest_task_outcome_can_update_the_quantity_condition() -> None:
    earlier = _outcome(recommendation_count_mode="default")
    latest = _outcome()
    projected = project_references(_references("specified", 2), Presentation(
        blocks=(*earlier.blocks, *latest.blocks),
    ))
    assert projected.recommendation_count_mode == "specified"
    assert projected.requested_recommendation_count == 2


def test_an_explicit_quantity_condition_does_not_require_a_turn_intent() -> None:
    projected = project_references(_references("unlimited"), _outcome(
        intent=None, recommendation_count_mode="specified", requested_recommendation_count=2,
    ))
    assert projected.recommendation_count_mode == "specified"
    assert projected.requested_recommendation_count == 2


@pytest.mark.parametrize("kind", ["references", "outcome"])
@pytest.mark.parametrize(("mode", "count"), [
    ("default", None), ("specified", 1), ("specified", 2), ("specified", 20),
    ("unlimited", None), (None, None),
])
def test_quantity_fields_round_trip_with_legacy_none_keys_omitted(
    kind: str, mode: CountMode | None, count: int | None,
) -> None:
    payload: dict[str, object] = {
        "recommendation_count_mode": mode, "requested_recommendation_count": count,
    }
    model: SessionReferences | TaskOutcome
    restored: SessionReferences | TaskOutcome
    if kind == "references":
        model = SessionReferences.model_validate(payload)
        restored = SessionReferences.model_validate_json(model.model_dump_json())
    else:
        model = TaskOutcome.model_validate({
            "task_mode": "shopping", "outcome": "unknown", **payload,
        })
        restored = TaskOutcome.model_validate_json(model.model_dump_json())
    assert restored.recommendation_count_mode == mode
    assert restored.requested_recommendation_count == count
    assert ("recommendation_count_mode" in model.model_dump()) is (mode is not None)
    assert ("requested_recommendation_count" in model.model_dump()) is (count is not None)


@pytest.mark.parametrize("kind", ["references", "outcome"])
@pytest.mark.parametrize(("mode", "count"), [
    ("specified", None), ("default", 2), ("unlimited", 2), (None, 2),
    ("specified", True), ("specified", False), ("specified", 0), ("specified", 21),
    ("specified", 2.0), ("specified", "2"), ("unknown", None),
])
def test_inconsistent_modes_and_non_strict_or_out_of_range_counts_are_rejected(
    kind: str, mode: object, count: object,
) -> None:
    payload = {"recommendation_count_mode": mode, "requested_recommendation_count": count}
    with pytest.raises(ValidationError):
        if kind == "references":
            SessionReferences.model_validate(payload)
        else:
            TaskOutcome.model_validate({"task_mode": "shopping", "outcome": "unknown", **payload})


def test_historical_recommendation_length_is_not_a_quantity_schema_constraint() -> None:
    old = task_of(snapshot())
    assert len(old.recommendations) == 1
    explained = TaskOutcome.model_validate({
        **old.model_dump(mode="json"), "intent": "explain_recommendation",
        "recommendation_count_mode": "specified", "requested_recommendation_count": 2,
    })
    assert explained.recommendations == old.recommendations
    assert explained.requested_recommendation_count == 2


def test_truly_legacy_models_do_not_gain_new_serialized_keys() -> None:
    refs = SessionReferences.model_validate({"selected_task": "shopping"})
    task = TaskOutcome(task_mode="shopping", intent="recommend", outcome="unknown")
    for model in (refs, task):
        assert model.recommendation_count_mode is None
        assert model.requested_recommendation_count is None
        assert "recommendation_count_mode" not in model.model_dump(mode="json")
        assert "requested_recommendation_count" not in model.model_dump(mode="json")
