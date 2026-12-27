# ruff: noqa: RUF001
"""Keep verified choices when only narration fails, and replay complete history honestly."""

import json
from collections.abc import Mapping

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import (
    Presentation,
    ProductData,
    ProductSearchBlock,
    ProductSearchData,
)
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import to_mutable_json_object
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, answer, observation
from tests.agent.runtime.test_shopping_guard_v6 import _observed


def _three_choices(summary: str = "按实际需要考虑以下商品。") -> str:
    return json.dumps(
        {
            "outcome": "answer",
            "content": summary,
            "recommendations": [
                {
                    "product_id": str(IDS[i]),
                    "reason": f"日常使用的第{i + 1}个选择，可按需要考虑。",
                    "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.description"}],
                }
                for i in range(3)
            ],
        },
        ensure_ascii=False,
    )


def _history() -> TaskOutcomeBlock:
    _, saved = verify_shopping_answer(
        _three_choices(), (observation(),), intent="recommend", constraints={}
    )
    assert len(saved.data.recommendations) == 3
    return saved


@pytest.mark.parametrize(
    "bad_intro",
    [
        "这三款都有RGB灯效。",
        "你明确说过喜欢红色。",
        "已按你的要求排除耳机和音箱。",
        "全部续航399小时。",
    ],
)
def test_invalid_intro_preserves_verified_three_choices(bad_intro: str) -> None:
    text, block = verify_shopping_answer(
        _three_choices(bad_intro),
        (observation(),),
        intent="recommend",
        constraints={},
        user_message="推荐三款",
    )
    assert block.data.outcome == "verified"
    assert [r.product_id for r in block.data.recommendations] == list(IDS[:3])
    assert bad_intro not in text and block.data.summary != bad_intro
    assert block.data.answer_origin == "fallback" and block.data.issues
    assert block.data.free_text_support == "unverified"
    assert all(r.reason in text for r in block.data.recommendations)


@pytest.mark.parametrize("defect", ["reason", "duplicate", "identity", "budget"])
def test_invalid_choice_cannot_be_saved_by_intro_fallback(defect: str) -> None:
    value = json.loads(_three_choices("都有RGB灯效。"))
    constraints: dict[str, JsonValue] = {}
    if defect == "reason":
        value["recommendations"][0]["reason"] = "续航399小时。"
    elif defect == "duplicate":
        value["recommendations"][1] = value["recommendations"][0]
    elif defect == "identity":
        value["recommendations"][0]["product_id"] = "d5000000-0000-4000-8000-999999999999"
    else:
        constraints = {"max_price_minor": 1, "currency": "CNY"}
    _, block = verify_shopping_answer(
        json.dumps(value), (observation(),), intent="recommend", constraints=constraints
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


@pytest.mark.parametrize(
    "bad_why",
    ["上次推荐键盘，因为你喜欢红色。", "现在价格是99元。", "上次推荐的保温杯续航399小时。"],
)
def test_invalid_explanation_replays_saved_reasons_without_rejected_claim(bad_why: str) -> None:
    saved = _history()
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": bad_why}),
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(saved,)),
    )
    assert bad_why not in text and "上次" in text
    assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
    assert block.data.issues and "哪一件" not in text
    assert block.data.recommendations == saved.data.recommendations
    assert all(r.reason in text for r in saved.data.recommendations)


def test_requested_ordinal_replays_only_that_reason_without_renumbering() -> None:
    saved = _history()
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": "你喜欢红色。"}),
        (),
        intent="explain_recommendation",
        constraints={},
        user_message="为什么推荐第二款？",
        previous=Presentation(blocks=(saved,)),
    )
    assert block.data.outcome == "verified"
    assert saved.data.recommendations[1].reason in text and "2." in text
    assert saved.data.recommendations[0].reason not in text
    assert saved.data.recommendations[2].reason not in text


@pytest.mark.parametrize(
    "defect", ["truncated", "duplicate", "missing_ref", "ordinal", "ambiguous"]
)
def test_incomplete_or_ambiguous_history_stays_unknown(defect: str) -> None:
    saved = _history()
    if defect == "duplicate":
        saved = saved.model_copy(
            update={
                "data": saved.data.model_copy(
                    update={"recommendations": (saved.data.recommendations[0],) * 3}
                )
            }
        )
    elif defect == "missing_ref":
        saved = saved.model_copy(update={"data": saved.data.model_copy(update={"facts": ()})})
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": "你喜欢红色。"}),
        (),
        intent="explain_recommendation",
        constraints={},
        user_message=(
            "为什么推荐第四款？"
            if defect == "ordinal"
            else "第一款还是第二款？"
            if defect == "ambiguous"
            else "为什么推荐这些？"
        ),
        previous=Presentation(blocks=(saved,), truncated=defect == "truncated"),
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations
    assert "喜欢红色" not in text


def test_matching_saved_card_supplies_unreferenced_sourced_boolean() -> None:
    observed = _observed(False)
    _, saved = verify_shopping_answer(
        answer(reason="降噪不支持，可按实际需要考虑。"),
        (observed,),
        intent="recommend",
        constraints={},
    )
    saved = saved.model_copy(
        update={
            "data": saved.data.model_copy(
                update={
                    "facts": tuple(
                        f for f in saved.data.facts if not f.path.endswith("noise_cancelling")
                    )
                }
            )
        }
    )
    assert isinstance(observed.output, Mapping)
    items = to_mutable_json_object(observed.output)["items"]
    assert isinstance(items, list)
    product = ProductData.model_validate(items[3])
    cards = ProductSearchBlock(
        data=ProductSearchData(
            items=(product,), has_more=False, next_offset=None, display_mode="recommendation"
        )
    )
    why = "上次推荐的键盘不支持降噪，原理由是按实际需要考虑。"
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": why}),
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(cards, saved)),
    )
    assert text == why and block.data.answer_origin == "grounded"


def test_unmatched_card_does_not_supply_specification_to_saved_subject() -> None:
    _, saved = verify_shopping_answer(
        answer(reason="可按实际需要考虑。"), (observation(),), intent="recommend", constraints={}
    )
    observed = _observed(False)
    assert isinstance(observed.output, Mapping)
    items = to_mutable_json_object(observed.output)["items"]
    assert isinstance(items, list)
    product = ProductData.model_validate(items[3]).model_copy(update={"product_id": IDS[0]})
    cards = ProductSearchBlock(
        data=ProductSearchData(
            items=(product,), has_more=False, next_offset=None, display_mode="recommendation"
        )
    )
    why = "上次推荐的键盘不支持降噪。"
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": why}),
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(cards, saved)),
    )
    assert why not in text and block.data.answer_origin == "fallback" and block.data.issues
    assert saved.data.recommendations[0].reason in text


def test_prefixed_references_are_canonical_before_saving() -> None:
    value = json.loads(answer())
    value["recommendations"][0]["fact_refs"][0]["path"] = "output.items.3.description"
    _, saved = verify_shopping_answer(
        json.dumps(value), (observation(),), intent="recommend", constraints={}
    )
    ref = saved.data.recommendations[0].fact_refs[0]
    assert ref.path == "items.3.description"
    assert any(f.tool_call_id == ref.tool_call_id and f.path == ref.path for f in saved.data.facts)


def test_history_replay_notes_changed_constraints_only_when_they_changed() -> None:
    saved = _history()
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": "你喜欢红色。"}),
        (),
        intent="explain_recommendation",
        constraints={"use_case": "office"},
        previous=Presentation(blocks=(saved,)),
    )
    assert block.data.outcome == "verified"
    assert "当前要求与上次不同" in text
    text, _ = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": "你喜欢红色。"}),
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(saved,)),
    )
    assert "当前要求与上次不同" not in text


def test_invalid_explanation_json_can_replay_complete_saved_history() -> None:
    saved = _history()
    text, block = verify_shopping_answer(
        "invalid JSON with invented history",
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(saved,)),
    )
    assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
    assert all(r.reason in text for r in saved.data.recommendations)
    assert "invalid JSON" not in text


def test_overlong_intro_is_replaced_without_losing_valid_choices() -> None:
    text, block = verify_shopping_answer(
        _three_choices("请按实际需求考虑。" * 150),
        (observation(),),
        intent="recommend",
        constraints={},
    )
    assert len(block.data.recommendations) == 3
    assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
    assert block.data.summary is not None and len(block.data.summary) <= 1000
    assert len(text) < 1000


def test_legacy_office_replay_does_not_claim_catalog_facts_prove_office_fit() -> None:
    saved = _history()
    saved = saved.model_copy(
        update={"data": saved.data.model_copy(update={"constraints": {"use_case": "office"}})}
    )
    text, block = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": "你喜欢红色。"}),
        (),
        intent="explain_recommendation",
        constraints={"use_case": "office"},
        previous=Presentation(blocks=(saved,)),
    )
    assert block.data.outcome == "verified"
    assert "不足以证明商品适合当前办公用途" in text
    assert "当前要求与上次不同" not in text
