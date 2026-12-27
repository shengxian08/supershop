# ruff: noqa: RUF001
"""Regression cases for typed, subject-bound shopping evidence."""

import json
from collections.abc import Mapping

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object, to_mutable_json_object
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, answer, observation


def changed_description(description: str, call_id: str = "search") -> ToolSuccess:
    observed = observation()
    assert isinstance(observed.output, Mapping)
    output = to_mutable_json_object(observed.output)
    items = output["items"]
    assert isinstance(items, list) and isinstance(items[3], dict)
    items[3]["description"] = description
    return observed.model_copy(update={"output": to_json_object(output), "tool_call_id": call_id})


@pytest.mark.parametrize(
    "reason",
    [
        "这款键盘续航399小时。",
        "这款键盘支持蓝牙5.3。",
        "这款键盘采用铝合金。",
        "这款键盘有RGB灯效。",
        "这款键盘重量399克。",
        "这款键盘支持降噪。",
        "这款键盘绝对耐用。",
        "你明确说过喜欢红色，所以选这款。",
    ],
)
def test_unsupported_claims_are_rejected(reason: str) -> None:
    _, block = verify_shopping_answer(
        answer(reason=reason), (observation(),), intent="recommend", constraints={}
    )
    assert block.data.outcome == "unknown"


def test_negative_description_does_not_satisfy_required_feature() -> None:
    observed = changed_description("不支持静音，适合桌面工作。")
    _, block = verify_shopping_answer(
        answer(reason="适合桌面工作。"),
        (observed,),
        intent="recommend",
        constraints={"required_features": ["静音"]},
    )
    assert block.data.outcome == "unknown"


@pytest.mark.parametrize(
    "claim",
    [
        {"tool_call_id": "search", "path": "items.3.price_minor", "value": 1},
        {"tool_call_id": "search", "path": "items.0.price_minor", "value": 9900},
    ],
)
def test_structured_claim_values_and_subjects_are_validated(claim: dict[str, object]) -> None:
    value = json.loads(answer())
    value["facts"] = [claim]
    _, block = verify_shopping_answer(
        json.dumps(value), (observation(),), intent="recommend", constraints={}
    )
    assert block.data.outcome == "unknown"


def test_old_reference_cannot_override_latest_product_fact() -> None:
    latest = changed_description("仅适合游戏。", "latest")
    _, block = verify_shopping_answer(
        answer(), (observation(), latest), intent="recommend", constraints={}
    )
    assert block.data.outcome == "unknown"


@pytest.mark.parametrize(
    "text",
    [
        "上次推荐键盘，是因为它适合办公。",
        "你明确说过喜欢红色，因此推荐了这些。",
        "上次推荐的保温杯支持蓝牙5.3。",
    ],
)
def test_explanation_only_uses_saved_subjects_and_preferences(text: str) -> None:
    value = json.loads(answer())
    value["content"] = "这几件可以作为日常用品参考。"
    value["recommendations"] = [
        {
            "product_id": str(IDS[i]),
            "reason": "可以按实际需要考虑。",
            "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.description"}],
        }
        for i in range(3)
    ]
    _, saved = verify_shopping_answer(
        json.dumps(value), (observation(),), intent="recommend", constraints={}
    )
    assert len(saved.data.recommendations) == 3
    rendered, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": text}),
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(saved,)),
    )
    # V8 rejects the model claim while replaying the complete verified history.
    assert text not in rendered
    assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
    assert block.data.issues and all(r.reason in rendered for r in saved.data.recommendations)


def test_explanation_can_acknowledge_weak_match_and_unknown_habits() -> None:
    _, saved = verify_shopping_answer(
        answer(), (observation(),), intent="recommend", constraints={}
    )
    text = "上次推荐与需求的关联较弱，我还没有了解到你的习惯；蓝牙规格未提供。"
    content, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": text}),
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(saved,)),
    )
    assert content == text and block.data.free_text_support == "unverified"


def test_long_summary_never_raises_validation_error() -> None:
    value = json.loads(answer())
    value["content"] = "请按实际需求考虑。" * 150
    _, block = verify_shopping_answer(
        json.dumps(value), (observation(),), intent="recommend", constraints={}
    )
    assert block.data.summary is None or len(block.data.summary) <= 1000


def test_explicit_recommendation_count_is_not_stock() -> None:
    _, block = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={},
        user_message="推荐三款办公用品",
    )
    assert block.data.outcome == "unknown"
    _, single = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={},
        user_message="推荐一款，库存至少三件",
    )
    assert len(single.data.recommendations) == 1


def test_ordinal_replacement_intent_and_negative_category() -> None:
    decision = DialogueDecision(
        "换第二款，其他不变", "shopping", SessionReferences(), shopping_v2=True
    )
    assert decision.intent == "revise_recommendation"
    decision = DialogueDecision(
        "不需要杯子，换一批", "shopping", SessionReferences(), shopping_v2=True
    )
    assert decision.constraints.get("product_type") != "cup"
    assert "杯" in decision.constraints["exclude_terms"]  # type: ignore[operator]


def test_ordinary_purpose_is_soft_but_explicit_purpose_requirement_is_hard() -> None:
    for message in ("办公用，推荐几款", "必须静音，办公用"):
        decision = DialogueDecision(message, "shopping", SessionReferences(), shopping_v2=True)
        assert "use_case" in decision.preference_fields
    decision = DialogueDecision("必须用于办公", "shopping", SessionReferences(), shopping_v2=True)
    assert "use_case" not in decision.preference_fields


def test_reverse_wording_replacement_keeps_slots() -> None:
    original = json.loads(answer())
    original["content"] = "按用途考虑这些。"
    original["recommendations"] = [
        {
            "product_id": str(IDS[i]),
            "reason": "按实际用途考虑。",
            "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.description"}],
        }
        for i in range(3)
    ]
    _, saved = verify_shopping_answer(
        json.dumps(original), (observation(),), intent="recommend", constraints={}
    )
    original["recommendations"] = [
        original["recommendations"][2],
        json.loads(answer())["recommendations"][0],
        original["recommendations"][0],
    ]
    _, invalid = verify_shopping_answer(
        json.dumps(original),
        (observation(),),
        intent="revise_recommendation",
        constraints={},
        user_message="第二款换一个，其他不变",
        previous=Presentation(blocks=(saved,)),
    )
    assert invalid.data.outcome == "unknown"
    original["recommendations"] = [
        original["recommendations"][2],
        original["recommendations"][1],
        original["recommendations"][0],
    ]
    _, valid = verify_shopping_answer(
        json.dumps(original),
        (observation(),),
        intent="revise_recommendation",
        constraints={},
        user_message="第二款换一个，其他不变",
        previous=Presentation(blocks=(saved,)),
    )
    assert valid.data.outcome == "verified"


def test_description_numbers_are_typed_and_positive_evidence_remains_usable() -> None:
    observed = changed_description("支持蓝牙5.3，采用铝合金，有RGB灯效，续航40小时。")
    _, valid = verify_shopping_answer(
        answer(reason="支持蓝牙5.3，续航40小时。"), (observed,), intent="recommend", constraints={}
    )
    assert valid.data.outcome == "verified"
    _, invalid = verify_shopping_answer(
        answer(reason="续航399小时。"), (observed,), intent="recommend", constraints={}
    )
    assert invalid.data.outcome == "unknown"


@pytest.mark.parametrize("reason", ["续航399小时。", "蓝牙未知且采用铝合金。"])
def test_same_unit_or_adjacent_unknown_is_not_support(reason: str) -> None:
    observed = changed_description("测试累计399小时，适合办公。")
    _, block = verify_shopping_answer(
        answer(reason=reason), (observed,), intent="recommend", constraints={}
    )
    assert block.data.outcome == "unknown"


def test_summary_cannot_transfer_a_fact_between_selected_products() -> None:
    value = json.loads(answer(reason="公开介绍支持蓝牙5.3。"))
    value["content"] = "保温杯支持蓝牙5.3。"
    value["recommendations"].append(
        {
            "product_id": str(IDS[0]),
            "reason": "方便日常携带。",
            "fact_refs": [{"tool_call_id": "search", "path": "items.0.description"}],
        }
    )
    rendered, block = verify_shopping_answer(
        json.dumps(value),
        (changed_description("支持蓝牙5.3，适合办公。"),),
        intent="recommend",
        constraints={},
    )
    assert value["content"] not in rendered
    assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
    assert block.data.issues and len(block.data.recommendations) == 2


def test_explanation_rejects_structured_fact_fabrication() -> None:
    _, saved = verify_shopping_answer(
        answer(), (observation(),), intent="recommend", constraints={}
    )
    value = {
        "outcome": "answer",
        "content": "依据是之前的公开商品介绍。",
        "facts": [{"tool_call_id": "search", "path": "items.3.price_minor", "value": 1}],
    }
    rendered, block = verify_shopping_answer(
        json.dumps(value),
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(saved,)),
    )
    assert "上次" in rendered and saved.data.recommendations[0].reason in rendered
    assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
    assert block.data.issues and all(f.value != 1 for f in block.data.facts)


def test_wireless_is_positive_evidence_and_relevance_prose_is_allowed() -> None:
    observed = changed_description("支持无线连接，非常耐用，可整理桌面。")
    _, block = verify_shopping_answer(
        answer(reason="支持无线连接，耐用；可以支持减少桌面杂乱。"),
        (observed,),
        intent="recommend",
        constraints={},
    )
    assert block.data.outcome == "verified"


def test_stock_requirement_is_not_recommendation_count() -> None:
    _, block = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={},
        user_message="帮我看看，库存至少要三件",
    )
    assert len(block.data.recommendations) == 1
