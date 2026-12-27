# ruff: noqa: RUF001
"""Answer scope must not silently change the model's declared user intent."""

import pytest

from tests.agent.runtime.test_semantic_authority_v16 import authoritative, metadata
from tests.agent.runtime.test_semantic_evidence_source_v18 import sourced


@pytest.mark.parametrize("projected_intent", ["explain_recommendation", "recommend"])
def test_history_explanation_and_constraints_scope_conflict_instead_of_rewriting_intent(
    projected_intent: str,
) -> None:
    decision = authoritative("为什么推荐这些？")
    before = dict(decision.constraints)
    with pytest.raises(ValueError, match="answer_scope"):
        decision.accept_answer_metadata({
            "intent": projected_intent, "outcome": "answer",
            "content": "三件各覆盖一个办公用途。", "recommendations": [],
            "dialogue": {**sourced(), "intent": "explain_recommendation",
                         "answer_scope": "constraints"},
        })
    assert decision.intent is None
    assert decision.answer_scope is None
    assert not decision.semantic_confirmed
    assert decision.constraints == before


@pytest.mark.parametrize("scope", [None, "recommendations"])
def test_normal_history_explanation_keeps_its_intent(scope: str | None) -> None:
    decision = authoritative("为什么推荐这些？")
    decision.accept_answer_metadata({
        "intent": "explain_recommendation",
        "dialogue": {**sourced(), "intent": "explain_recommendation", "answer_scope": scope},
    })
    assert decision.intent == "explain_recommendation"
    assert decision.answer_scope == scope
    assert decision.semantic_confirmed


@pytest.mark.parametrize("intent", ["recommend", "revise_recommendation"])
def test_legitimate_requirement_explanation_keeps_constraints_scope(intent: str) -> None:
    decision = authoritative("哪些认证和输出要求还需要核实？")
    decision.accept_answer_metadata({
        "intent": intent, "outcome": "unknown", "recommendations": [],
        "dialogue": {**sourced(required_features=["认证", "输出要求"]),
                     "intent": intent, "answer_scope": "constraints"},
    })
    assert decision.intent == intent
    assert decision.answer_scope == "constraints"
    assert decision.constraints["required_features"] == ["认证", "输出要求"]


def test_final_intent_refinement_cannot_leave_a_conflicting_scope_or_changed_intent() -> None:
    decision = authoritative("说明目前的条件和上次选择")
    decision.validate_metadata({**sourced(), "answer_scope": "constraints"})
    with pytest.raises(ValueError, match="answer_scope"):
        decision.accept_answer_metadata({"intent": "explain_recommendation", "outcome": "answer"})
    assert decision.intent == "recommend"
    assert decision.answer_scope == "constraints"
    assert decision.semantic_confirmed
    decision.accept_answer_metadata({
        "intent": "explain_recommendation", "dialogue": {
            "intent": "explain_recommendation", "answer_scope": "recommendations",
        },
    })
    assert str(decision.intent) == "explain_recommendation"
    assert str(decision.answer_scope) == "recommendations"


def test_complete_final_envelope_rolls_back_a_valid_delta_before_intent_scope_conflict() -> None:
    message = "价格上限撤掉，再说明现有条件"
    decision = authoritative(message)
    decision.validate_metadata({**sourced(), "answer_scope": "constraints"})
    before = dict(decision.constraints)
    with pytest.raises(ValueError, match="answer_scope"):
        decision.accept_answer_metadata({
            "intent": "explain_recommendation",
            "dialogue": {"updates": {"max_price_minor": None}, "evidence": {},
                         "evidence_source": "current_user_message"},
        })
    assert decision.constraints == before
    assert decision.intent == "recommend"
    assert decision.answer_scope == "constraints"
    assert not decision.removed_constraints
    assert not decision.explicit_constraint_change


@pytest.mark.parametrize("projected_intent", [
    "explain_recommendation", "product_detail", "tracking",
])
def test_redundant_top_level_intent_cannot_veto_authoritative_nested_decision(
    projected_intent: str,
) -> None:
    decision = authoritative("预算200元")
    decision.accept_answer_metadata({
        "intent": projected_intent,
        "dialogue": {**metadata("预算200元", max_price_minor=20000),
                     "intent": "recommend", "answer_scope": "recommendations"},
    })
    assert decision.constraints["max_price_minor"] == 20000
    assert decision.intent == "recommend" and decision.answer_scope == "recommendations"
    assert decision.semantic_confirmed


def test_recommend_and_revise_aliases_do_not_discard_authoritative_nested_intent() -> None:
    decision = authoritative("再推荐三件")
    decision.accept_answer_metadata({
        "intent": "recommend", "dialogue": {**sourced(), "intent": "revise_recommendation"},
    })
    assert decision.intent == "revise_recommendation"


def test_confirmed_final_intent_and_scope_are_validated_as_one_effective_decision() -> None:
    decision = authoritative("先解释选择，再说明待核实的条件")
    decision.validate_metadata({
        **sourced(), "intent": "explain_recommendation", "answer_scope": "recommendations",
    })
    decision.accept_answer_metadata({
        "intent": "recommend", "outcome": "unknown", "dialogue": {
            "updates": {}, "evidence": {}, "answer_scope": "constraints",
        },
    })
    assert decision.intent == "recommend"
    assert decision.answer_scope == "constraints"


def test_first_final_intent_cannot_fill_a_missing_required_nested_intent() -> None:
    decision = authoritative("说明待核实的条件")
    with pytest.raises(ValueError, match="First semantic decision"):
        decision.accept_answer_metadata({
            "intent": "recommend", "outcome": "unknown", "dialogue": {
                "updates": {}, "evidence": {}, "answer_scope": "constraints",
            },
        })
    assert decision.intent is None and not decision.semantic_confirmed


def test_scope_schema_offers_normal_recommendations_and_special_constraints_explicitly() -> None:
    schema = authoritative("为什么推荐这些？").metadata_schema()
    options = schema["properties"]["answer_scope"]["anyOf"]
    assert next(option["enum"] for option in options if "enum" in option) == [
        "recommendations", "constraints",
    ]
