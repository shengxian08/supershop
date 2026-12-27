# ruff: noqa: RUF001
"""An exhausted search may preserve fewer verified choices than requested."""

import json
from typing import Any

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import (
    recommendation_presentation,
    verify_shopping_answer,
)
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation
from tests.agent.runtime.test_shopping_quality_recovery_v8 import _history


def _payload(indices: tuple[int, ...] = (2, 0), *, summary: str = "本次只能核实两款。") -> str:
    items: list[dict[str, Any]] = json.loads(observation().model_dump_json())["output"]["items"]
    return json.dumps({
        "outcome": "answer", "content": summary,
        "recommendations": [
            {"product_id": str(IDS[index]), "reason": f"公开名称为{items[index]['name']}。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{index}.name"}]}
            for index in indices
        ],
    }, ensure_ascii=False)


@pytest.mark.parametrize("summary", [
    "本次查询只有两款符合当前条件，不够你要求的三款。",
    "全商城只有这两款，其他商品都不符合条件。",
    "这两款完全防水。",
])
def test_exhausted_search_retains_two_verified_choices_reasons_and_cards(summary: str) -> None:
    source = observation()
    text, block = verify_shopping_answer(
        _payload(summary=summary), (source,), intent="recommend",
        constraints={"currency": "CNY", "max_price_minor": 12000},
        user_message="推荐三款，每款120元以内",
    )
    assert block.data.outcome == "verified", block.data.issues
    assert tuple(item.product_id for item in block.data.recommendations) == (IDS[2], IDS[0])
    assert block.data.summary is not None
    assert block.data.summary.startswith("本次已核实候选只有2款，少于要求3款")
    assert "全商城" not in text and "完全防水" not in text
    assert text.index("1. **帆布收纳包") < text.index("2. **随行保温杯")
    assert "3. **" not in text and "公开名称为帆布收纳包。" in text
    assert "公开名称为随行保温杯。" in text
    assert {fact.product_id for fact in block.data.facts} == {IDS[2], IDS[0]}
    cards = recommendation_presentation(None, block, observations=(source,))
    assert cards is not None and isinstance(cards.blocks[0], ProductSearchBlock)
    assert tuple(item.product_id for item in cards.blocks[0].data.items) == (IDS[2], IDS[0])


@pytest.mark.parametrize("indices,budget", [((2, 0), 15000), ((0,), 12000), ((2, 0, 1, 3), 50000)])
def test_shortage_does_not_allow_omitted_eligible_choices_or_supersets(
    indices: tuple[int, ...], budget: int,
) -> None:
    _, block = verify_shopping_answer(
        _payload(indices), (observation(),), intent="recommend",
        constraints={"currency": "CNY", "max_price_minor": budget},
        user_message="推荐三款",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


@pytest.mark.parametrize("has_more", [True, None, 0])
def test_shortage_requires_explicitly_exhausted_search(has_more: bool | int | None) -> None:
    source = observation()
    output = json.loads(source.model_dump_json())["output"]
    if has_more is None:
        output.pop("has_more")
    else:
        output["has_more"] = has_more
    source = source.model_copy(update={"output": to_json_object(output)})
    _, block = verify_shopping_answer(
        _payload(), (source,), intent="recommend",
        constraints={"currency": "CNY", "max_price_minor": 12000},
        user_message="推荐三款",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


@pytest.mark.parametrize("tool_name", ["compare_products", "get_product_detail"])
def test_detail_or_comparison_is_not_an_exhausted_search_pool(tool_name: str) -> None:
    source = observation().model_copy(update={"tool_name": tool_name})
    _, block = verify_shopping_answer(
        _payload(), (source,), intent="recommend",
        constraints={"currency": "CNY", "max_price_minor": 12000},
        user_message="推荐三款",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


def test_partial_search_cannot_be_certified_by_a_different_completed_search() -> None:
    incomplete = observation().model_copy(update={
        "tool_call_id": "incomplete",
        "output": to_json_object({"items": [], "has_more": True}),
    })
    _, block = verify_shopping_answer(
        _payload(), (incomplete, observation()), intent="recommend",
        constraints={"currency": "CNY", "max_price_minor": 12000},
        user_message="推荐三款",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


def test_unknown_hard_feature_is_not_counted_as_an_eligible_third_choice() -> None:
    source = observation()
    output = json.loads(source.model_dump_json())["output"]
    for index in (0, 1):
        output["items"][index]["specifications"] = {
            "source": "公开规格", "noise_cancelling": True,
        }
    source = source.model_copy(update={"output": to_json_object(output)})
    _, block = verify_shopping_answer(
        _payload((1, 0)), (source,), intent="recommend",
        constraints={"noise_cancelling": True}, user_message="推荐三款，必须支持降噪",
    )
    assert block.data.outcome == "verified", block.data.issues
    assert tuple(item.product_id for item in block.data.recommendations) == (IDS[1], IDS[0])


def test_an_empty_completed_search_does_not_certify_detail_only_choices() -> None:
    source = observation().model_copy(update={"tool_name": "get_product_detail"})
    empty = ToolSuccess(
        tool_call_id="empty", tool_name="search_products_filtered",
        output=to_json_object({"items": [], "has_more": False}),
    )
    _, block = verify_shopping_answer(
        _payload(), (empty, source), intent="recommend",
        constraints={"currency": "CNY", "max_price_minor": 12000},
        user_message="推荐三款",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


@pytest.mark.parametrize("fault", ["reference", "hard_feature", "invented_reason"])
def test_shortage_never_weakens_product_or_reference_validation(fault: str) -> None:
    payload = json.loads(_payload())
    constraints: dict[str, Any] = {"currency": "CNY", "max_price_minor": 12000}
    if fault == "reference":
        payload["recommendations"][0]["fact_refs"][0]["path"] = "items.1.name"
    elif fault == "hard_feature":
        constraints["noise_cancelling"] = True
    else:
        payload["recommendations"][0]["reason"] = "这款完全防水。"
    _, block = verify_shopping_answer(
        json.dumps(payload, ensure_ascii=False), (observation(),), intent="recommend",
        constraints=constraints, user_message="推荐三款",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


def test_shortage_cannot_shrink_a_local_replacement_list() -> None:
    source = observation()
    output = json.loads(source.model_dump_json())["output"]
    for index in (0, 2):
        output["items"][index]["available"] = 0
    source = ToolSuccess.model_validate({**source.model_dump(), "output": output})
    _, block = verify_shopping_answer(
        _payload((3, 1)), (source,), intent="revise_recommendation", constraints={},
        user_message="换第一款，整份推荐三款，其余两款保持不变",
        previous=Presentation(blocks=(_history(),)),
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations
    assert any("只替换指定款" in issue for issue in block.data.issues)
