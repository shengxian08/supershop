"""A request for missing evidence is about conditions, not phantom old recommendations."""

import json

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.runtime.shopping_answers import (
    recommendation_presentation,
    verify_shopping_answer,
)
from tests.agent.runtime.test_shopping_dialogue_v2 import observation


def test_constraint_explanation_lists_unverified_requirements_without_old_products() -> None:
    constraints: dict[str, JsonValue] = {
        "required_features": ["指定实验室检测报告", "明确兼容指定系统版本"],
        "max_price_minor": 20000, "currency": "CNY", "exclude_terms": ["耳机"],
    }
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "unknown", "content": "无法确认。"}), (),
        intent="recommend", answer_scope="constraints", constraints=constraints,
        user_message="只告诉我目前哪些条件无法核实。",
    )
    assert block.data.intent == "recommend" and block.data.outcome == "unknown"
    assert block.data.constraints == constraints
    assert "指定实验室检测报告" in text and "明确兼容指定系统版本" in text
    assert "证据" in text and "200.00" in text and "耳机" in text
    assert "哪一件" not in text and "上次推荐" not in text
    assert not block.data.recommendations and not block.data.facts
    assert recommendation_presentation(None, block, observations=()) is None


def test_constraint_scope_cannot_certify_model_claims_or_publish_choices() -> None:
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": "所有商品都已通过认证。",
                    "recommendations": [{"product_id": "invented"}]}),
        (observation(),), intent="recommend", answer_scope="constraints",
        constraints={"required_features": ["静音认证报告"]},
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations
    assert "所有商品都已通过认证" not in text
    assert "静音认证报告" in text
    assert "全部商品都不支持" not in text


def test_constraint_scope_preserves_false_requirement_without_claiming_product_support() -> None:
    text, block = verify_shopping_answer(
        "{}", (), intent="recommend", answer_scope="constraints",
        constraints={"noise_cancelling": False, "wearing_style": "over_ear",
                     "use_case": "office"}, preference_fields=("use_case",),
    )
    assert block.data.constraints["noise_cancelling"] is False
    assert "不支持降噪" in text and "头戴式" in text
    assert "办公" in text and block.data.preference_fields == ("use_case",)
    assert "现有记录" in text and block.data.outcome == "unknown"


def test_no_recorded_conditions_do_not_invent_a_gap_or_prior_product() -> None:
    text, block = verify_shopping_answer(
        "{}", (), intent="recommend", answer_scope="constraints", constraints={},
    )
    assert block.data.outcome == "needs_input" and not block.data.constraints
    assert "还没有" in text and "条件" in text
    assert "上次推荐" not in text and not block.data.recommendations


def test_maximum_legal_requirements_keep_full_answer_and_bounded_summary() -> None:
    requirements = [f"第{index}项" + "需要明确的产品资料" * 12 for index in range(10)]
    requirements = [item[:100] for item in requirements]
    text, block = verify_shopping_answer(
        "{}", (), intent="recommend", answer_scope="constraints",
        constraints={"required_features": list[JsonValue](requirements)},
    )
    assert all(item in text for item in requirements)
    assert block.data.constraints["required_features"] == requirements
    assert block.data.summary is not None and len(block.data.summary) <= 1000
    assert block.data.outcome == "unknown"


def test_catalog_conditions_are_reported_as_retained_requirements() -> None:
    constraints: dict[str, JsonValue] = {
        "category": "digital", "available_only": True, "query": "机械键盘",
        "query_terms": ["键盘", "办公"], "preferred_use_case": "office",
        "currency": "CNY", "sort_by": "price_asc",
    }
    text, block = verify_shopping_answer(
        "{}", (), intent="recommend", answer_scope="constraints", constraints=constraints,
    )
    assert block.data.outcome == "unknown" and block.data.constraints == constraints
    assert all(item in text for item in ("数码", "有货", "机械键盘", "办公", "CNY", "价格从低到高"))
    assert "还没有可列出" not in text and not block.data.recommendations


@pytest.mark.parametrize("intent", ["explain_recommendation", "compare", "product_detail"])
def test_constraints_scope_cannot_rewrite_a_different_verified_intent(intent: str) -> None:
    from ecommerce_agent.agent.models.dialogue import DialogueMetadata

    metadata = DialogueMetadata.model_validate({"intent": intent})
    assert metadata.intent is not None
    _, block = verify_shopping_answer(
        "{}", (), intent=metadata.intent, answer_scope="constraints",
        constraints={"use_case": "office"},
    )
    assert block.data.intent == intent and block.data.outcome == "unknown"
    assert block.data.issues and not block.data.recommendations


def test_constraints_scope_preserves_legal_revision_intent() -> None:
    _, block = verify_shopping_answer(
        "{}", (), intent="revise_recommendation", answer_scope="constraints",
        constraints={"required_features": ["静音认证"]},
    )
    assert block.data.intent == "revise_recommendation" and block.data.outcome == "unknown"
