# ruff: noqa: RUF001
"""V9 review and real-development reproductions; no external model calls."""

import json
from collections.abc import Mapping

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object, to_mutable_json_object
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, answer, observation


def _observed(noise: bool | None = False, source: str | None = "published") -> ToolSuccess:
    observed = observation()
    assert isinstance(observed.output, Mapping)
    data = to_mutable_json_object(observed.output)
    rows = data["items"]
    assert isinstance(rows, list) and isinstance(rows[3], dict)
    rows[3]["specifications"] = {
        "noise_cancelling": noise,
        "weight_g": 210,
        "battery_hours": 32,
        "source": source,
    }
    return observed.model_copy(update={"output": to_json_object(data)})


@pytest.mark.parametrize(("ordinal", "grounded"), [("第一款", True), ("第二款", False)])
def test_historical_unknown_noise_uses_resolved_ordinal(ordinal: str, grounded: bool) -> None:
    value = json.loads(answer())
    value["content"] = "按实际需要参考这两款。"
    value["recommendations"] = [
        {
            "product_id": str(IDS[i]),
            "reason": "可按实际用途考虑。",
            "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.description"}],
        }
        for i in (0, 3)
    ]
    _, saved = verify_shopping_answer(
        json.dumps(value), (_observed(),), intent="recommend", constraints={}
    )
    assert len(saved.data.recommendations) == 2
    content = ordinal + "降噪未知。"
    text, result = verify_shopping_answer(
        json.dumps({"outcome": "answer", "content": content}),
        (),
        intent="explain_recommendation",
        constraints={},
        user_message=f"为什么推荐{ordinal}？",
        previous=Presentation(blocks=(saved,)),
    )
    assert (result.data.answer_origin == "grounded") is grounded
    assert (text == content) is grounded
    if not grounded:
        assert result.data.issues and "上次" in text and content not in text


@pytest.mark.parametrize(
    "phrase",
    [
        "降噪一项标注为不支持。",
        "降噪功能标注为不支持。",
        "降噪支持情况标注为否。",
        "降噪一项标注为‘不支持’。",
    ],
)
@pytest.mark.parametrize("noise", [False, True, None])
def test_marked_negative_support_matches_known_boolean(phrase: str, noise: bool | None) -> None:
    reason = "公开规格重量210克、续航约32小时，" + phrase
    text, result = verify_shopping_answer(
        answer(reason=reason), (_observed(noise),), intent="recommend", constraints={}
    )
    assert (result.data.outcome == "verified") is (noise is False)
    if noise is False:
        assert reason in text and result.data.answer_origin == "grounded"
    else:
        assert reason not in text


def test_actual_development_negative_reason_is_preserved() -> None:
    reason = (
        "如果你主要通勤或办公、希望机身轻一些，可以考虑这款；"
        "公开规格重量210克、续航约32小时，降噪一项标注为不支持。"
    )
    text, result = verify_shopping_answer(
        answer(reason=reason), (_observed(),), intent="recommend", constraints={}
    )
    assert result.data.outcome == "verified" and reason in text
    assert result.data.answer_origin == "grounded" and not result.data.issues


def test_unsourced_boolean_does_not_authorize_marked_negative_claim() -> None:
    _, result = verify_shopping_answer(
        answer(reason="降噪一项标注为不支持。"),
        (_observed(False, None),),
        intent="recommend",
        constraints={},
    )
    assert result.data.outcome == "unknown"


@pytest.mark.parametrize("noise", [False, True])
def test_support_boolean_does_not_authorize_effect_guarantee(noise: bool) -> None:
    reason = "降噪一项标注为" + ("支持" if noise else "不支持") + "，可以完全隔绝所有噪音。"
    _, result = verify_shopping_answer(
        answer(reason=reason), (_observed(noise),), intent="recommend", constraints={}
    )
    assert result.data.outcome == "unknown"
