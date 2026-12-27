# ruff: noqa: RUF001
"""Selected-product evidence does not establish candidate-wide or extra capability claims."""

import json
from pathlib import Path

import pytest

from ecommerce_agent.agent.runtime.comparison_differences import strip_verified_differences
from ecommerce_agent.agent.runtime.shopping_answers import _unsupported_text
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object


@pytest.mark.parametrize("text", [
    "它是本次候选中唯一有明确办公用途标注的一款。",
    "这款是唯一适合办公的商品。",
])
def test_historical_selected_subset_cannot_prove_candidate_wide_uniqueness(text: str) -> None:
    subjects: list[dict[str, object]] = [
        {"name": "演示耳机", "specifications.use_cases": ("office",),
         "description": "办公用途样品。"},
    ]
    assert _unsupported_text(text, subjects, {"use_case": "office"}, historical=True)


@pytest.mark.parametrize("text", [
    "这些记录不能证明它是唯一有办公标注的一款。",
    "它并非唯一适合办公的商品。",
])
def test_explicit_denial_does_not_assert_uniqueness(text: str) -> None:
    assert not _unsupported_text(text, [{"name": "演示耳机", "description": "办公用途样品。"}],
                                 {"use_case": "office"}, historical=True)


@pytest.mark.parametrize("text", [
    "如果你希望办公时通话，可以考虑这款；公开用途包含办公。",
    "如果你想在办公时专注，可以考虑这款；公开用途包含办公。",
    "三款分别覆盖打字、照明与专注通话。",
])
def test_office_use_case_does_not_establish_calling_or_focus_capability(text: str) -> None:
    assert _unsupported_text(text, [{"name": "演示头戴耳机", "description": "办公用途样品。",
                                    "specifications.use_cases": ("office",)}],
                             {"use_case": "office"})


def test_calling_requirement_can_be_supported_by_a_positive_public_microphone_description() -> None:
    assert not _unsupported_text(
        "如果你希望办公时通话，可以考虑这款。",
        [{"name": "演示头戴耳机", "description": "配备麦克风，支持语音通话。"}], {},
    )


@pytest.mark.parametrize("text,description", [
    ("可保证通话清晰。", "支持语音通话。"),
    ("可确保办公时专注。", "适合办公专注使用。"),
])
def test_public_capability_does_not_prove_performance_guarantees(
    text: str, description: str,
) -> None:
    assert _unsupported_text(text, [{"name": "演示耳机", "description": description}], {})


def test_double_negation_cannot_disguise_positive_uniqueness() -> None:
    assert _unsupported_text("它并非不唯一。", [{"name": "演示耳机"}], {}, historical=True)


@pytest.mark.parametrize("text", ["推荐它用于通话而舒适度未知。", "它不支持通话。"])
def test_other_unknown_properties_or_negative_wording_cannot_establish_a_capability(
    text: str,
) -> None:
    assert _unsupported_text(text, [{"name": "演示耳机", "description": "办公用途。"}], {})


@pytest.mark.parametrize("text,description", [
    ("不能确认是否支持通话。", "办公用途。"),
    ("它不支持通话。", "公开说明：不支持语音通话。"),
    ("不保证兼容性，但如果你需要通话，可以考虑这款。", "支持语音通话。"),
])
def test_unknown_negative_and_positive_calling_statements_keep_their_own_scope(
    text: str, description: str,
) -> None:
    assert not _unsupported_text(text, [{"name": "演示耳机", "description": description}], {})


@pytest.mark.parametrize("text", [
    "演示键盘支持通话，演示台灯支持通话。",
    "演示键盘支持通话，如果需要通话，可以考虑演示台灯。",
    "演示台灯有语音通话功能。", "演示台灯通话能力很强。", "演示台灯专注效果很好。",
])
def test_each_capability_assertion_is_bound_to_its_own_product(text: str) -> None:
    assert _unsupported_text(text, [
        {"name": "演示键盘", "description": "支持语音通话。"},
        {"name": "演示台灯", "description": "办公用途。"},
    ], {})


@pytest.mark.parametrize("text", [
    "演示键盘支持通话，效果一定清晰。", "演示键盘通话一定清晰。",
    "演示键盘可以通话且保证效果清晰。", "演示键盘不是不能保证通话清晰。",
])
def test_following_performance_guarantee_is_not_a_capability_fact(text: str) -> None:
    assert _unsupported_text(text, [{"name": "演示键盘", "description": "支持语音通话。"}], {})


@pytest.mark.parametrize("text,description,unsupported", [
    ("演示台灯不能用于通话。", "不能用于通话。", False),
    ("演示台灯无法用于通话。", "无法用于通话。", False),
    ("演示台灯不具备通话功能。", "不具备通话功能。", False),
    ("无法确认演示台灯是否支持通话。", "办公用途。", False),
    ("演示台灯并非不支持通话。", "不支持语音通话。", True),
    ("演示台灯不是不支持通话。", "不支持语音通话。", True),
    ("演示台灯通话功能未知。", "不支持语音通话。", True),
    ("演示台灯是否支持通话未知。", "支持语音通话。", True),
])
def test_known_negative_positive_and_unknown_capability_states_stay_distinct(
    text: str, description: str, unsupported: bool,
) -> None:
    actual = _unsupported_text(text, [{"name": "演示台灯", "description": description}], {})
    assert actual is unsupported


def test_nonadjacent_double_negation_cannot_certify_uniqueness() -> None:
    assert _unsupported_text("它不是候选中不唯一的办公商品。", [{"name": "演示耳机"}], {},
                             historical=True)


@pytest.mark.parametrize("text", [
    "星河桌面机械键盘比台灯高210元。", "星河暖光阅读台灯比键盘低210元。",
    "续航上台灯比键盘低210元。", "重量上台灯比键盘低210元。",
    "价格上台灯比键盘轻300克。", "台灯比键盘低210元（每克）。",
])
def test_alias_prefix_dimension_and_wrapped_rates_are_validated(text: str) -> None:
    rows = [{"name": "桌面机械键盘", "price_minor": 39900, "currency": "CNY",
             "specifications.weight_g": 700, "specifications.battery_hours": 32},
            {"name": "暖光阅读台灯", "price_minor": 18900, "currency": "CNY",
             "specifications.weight_g": 400, "specifications.battery_hours": 16}]
    assert strip_verified_differences(text, rows, aliases={
        "台灯": "暖光阅读台灯", "键盘": "桌面机械键盘",
    }) is None


@pytest.mark.parametrize("extra", ["", "暖光阅读台灯不保证通话清晰。",
                                   "暖光阅读台灯是否支持通话未知，不能作保证。"])
def test_current_pair_category_aliases_keep_a_grounded_numeric_comparison(extra: str) -> None:
    row = json.loads((Path(__file__).parent / "fixtures/v26_comparison_aliases.json")
                     .read_text(encoding="utf-8"))
    request = ToolCallRequest.model_validate(row["request"])
    observation = ToolSuccess(tool_call_id=request.tool_call_id, tool_name=request.name,
        output=to_json_object({"items": row["products"], "has_more": False}))
    payload = json.loads(row["response"])
    payload.pop("dialogue", None)
    payload["content"] += extra
    text, block = verify_shopping_comparison(json.dumps(payload, ensure_ascii=False),
        (observation,), constraints={"use_case": "office"}, preference_fields=("use_case",),
        requests=(request,))
    assert text == payload["content"] and not block.data.issues


@pytest.mark.parametrize("claim", [
    "台灯比键盘低211元。", "星河台灯比键盘低210元。", "台灯Pro比键盘低210元。",
    "台灯比键盘续航低210元。", "台灯比键盘低210元/克。",
])
def test_alias_arithmetic_keeps_identity_dimension_and_rate_guards(claim: str) -> None:
    row = json.loads((Path(__file__).parent / "fixtures/v26_comparison_aliases.json")
                     .read_text(encoding="utf-8"))
    request = ToolCallRequest.model_validate(row["request"])
    observation = ToolSuccess(tool_call_id=request.tool_call_id, tool_name=request.name,
        output=to_json_object({"items": row["products"], "has_more": False}))
    payload = json.loads(row["response"])
    payload.pop("dialogue", None)
    payload["content"] += claim
    _, block = verify_shopping_comparison(json.dumps(payload, ensure_ascii=False), (observation,),
        constraints={"use_case": "office"}, preference_fields=("use_case",), requests=(request,))
    assert block.data.issues
