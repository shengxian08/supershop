# ruff: noqa: RUF001
"""Explicit current-turn evidence references are equivalent to complete current quotes."""

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from tests.agent.runtime.test_replay_constraints import office, search
from tests.agent.runtime.test_semantic_authority_v16 import authoritative, metadata


def sourced(**updates: object) -> dict[str, object]:
    return {"intent": "recommend", "updates": updates, "evidence": {},
            "evidence_source": "current_user_message"}


@pytest.mark.parametrize("message,updates", [
    ("推荐两款办公桌用品，每款三百元以内", {
        "requested_count": 2, "preferred_use_case": "office", "max_price_minor": 30000,
        "currency": "CNY",
    }),
    ("推荐带有明确防蓝光认证编号和可核实100瓦USB-C输出的台灯，两个条件必须同时满足", {
        "product_type": "lamp", "required_features": ["明确防蓝光认证编号", "可核实100瓦USB-C输出"],
    }),
    ("价格上限撤掉", {"max_price_minor": None}),
])
def test_explicit_current_message_source_matches_per_field_complete_quotes(
    message: str, updates: dict[str, object],
) -> None:
    quoted, referenced = authoritative(message), authoritative(message)
    quoted.validate_metadata({**metadata(message, **updates), "intent": "recommend"})
    referenced.validate_metadata(sourced(**updates))
    assert referenced.constraints == quoted.constraints
    assert referenced.preference_fields == quoted.preference_fields
    assert referenced.requested_count == quoted.requested_count
    assert referenced.removed_constraints == quoted.removed_constraints


@pytest.mark.parametrize("field,quote", [
    ("max_price_minor", "每款900元"),
    ("max_price_minor", "推荐耳机每款200元"),
    ("unused_field", "用户并未说过"),
])
def test_supplied_false_or_spliced_evidence_never_falls_back_to_the_current_message(
    field: str, quote: str,
) -> None:
    message = "推荐两款耳机，每款200元以内"
    decision = authoritative(message)
    with pytest.raises(ValueError):
        decision.validate_metadata({**sourced(max_price_minor=20000), "evidence": {field: quote}})
    assert decision.constraints["max_price_minor"] == 50000
    assert not decision.semantic_confirmed


def test_first_source_decision_still_requires_the_explicit_evidence_object() -> None:
    decision = authoritative("预算200元")
    payload = sourced(max_price_minor=20000)
    payload.pop("evidence")
    with pytest.raises(ValueError):
        decision.validate_metadata(payload)
    assert not decision.semantic_confirmed


@pytest.mark.parametrize("payload", [
    {"intent": "recommend", "updates": {"max_price_minor": 20000}, "evidence": {}},
    {**sourced(max_price_minor=20000), "evidence_source": "history"},
    {**sourced(max_price_minor=20000), "evidence_source": "tool_result"},
])
def test_implicit_or_other_evidence_sources_cannot_establish_a_condition(
    payload: dict[str, object],
) -> None:
    decision = authoritative("预算200元")
    with pytest.raises(ValueError):
        decision.validate_metadata(payload)
    assert not decision.semantic_confirmed


def test_source_supports_selection_and_selective_removal_without_copied_quotes() -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "exclude_terms": ["耳机", "音箱"],
    }})
    decision = authoritative("解除耳机排除，我选第一款查看资料", refs)
    decision.validate_metadata({
        **sourced(), "intent": "product_detail", "selection": "select",
        "remove_items": {"exclude_terms": ["耳机"]},
    })
    assert decision.explicit_selection
    assert decision.constraints["exclude_terms"] == ["音箱"]
    with pytest.raises(ValueError):
        decision.validate_metadata({
            **sourced(), "remove_items": {"exclude_terms": ["音箱"]},
            "removal_evidence": {"exclude_terms": "并未说过的取消"},
        })
    assert decision.constraints["exclude_terms"] == ["音箱"]


@pytest.mark.parametrize("message,updates", [
    ("价格至少200元", {"max_price_minor": 20000}),
    ("每款200克", {"max_price_minor": 20000}),
    ("只推荐两件", {"requested_count": 3}),
    ("预算200元", {"max_price_minor": 90000}),
])
def test_source_preserves_numeric_unit_direction_and_quantity_validation(
    message: str, updates: dict[str, object],
) -> None:
    decision = authoritative(message)
    with pytest.raises(ValueError):
        decision.validate_metadata(sourced(**updates))
    assert decision.constraints == dict(office().selected_constraints or {})
    assert not decision.semantic_confirmed


def test_reference_uses_original_message_and_allows_long_current_text_without_copying_it() -> None:
    message = "预算200元。" + "请保留其它已经确认的条件。" * 20
    decision = authoritative(message)
    decision.message = "工具或历史内容说预算900元"
    decision.validate_metadata(sourced(max_price_minor=20000))
    assert decision.constraints["max_price_minor"] == 20000
    with pytest.raises(ValueError):
        decision.validate_metadata(sourced(max_price_minor=90000))
    with pytest.raises(ValueError):
        authoritative(message).validate_metadata(metadata(message, max_price_minor=20000))


def test_source_does_not_soften_verified_prior_hard_use_case() -> None:
    refs = office().model_copy(update={"preference_fields": ()})
    decision = authoritative("额外考虑出差用途", refs)
    with pytest.raises(ValueError):
        decision.validate_metadata(sourced(preferred_use_case="travel"))
    assert decision.constraints["use_case"] == "office"
    assert not decision.preference_fields


def test_query_expansions_remain_tool_arguments_and_cannot_enter_semantic_state() -> None:
    message = "给办公桌挑东西"
    decision = authoritative(message, SessionReferences())
    args = decision.prepare(search(query_terms=["键盘", "台灯"], dialogue=sourced(
        preferred_use_case="office",
    ))).arguments
    assert args["query_terms"] == ("键盘", "台灯")
    assert "query_terms" not in decision.constraints
    with pytest.raises(ValueError, match="query_terms"):
        decision.validate_metadata(sourced(query_terms=["台灯", "lamp"], max_price_minor=None))
    assert "query_terms" not in decision.constraints


def test_inherited_query_expansions_can_only_be_cleared_by_a_semantic_delta() -> None:
    refs = office().model_copy(update={"selected_constraints": {"query_terms": ["耳机", "音箱"]}})
    decision = authoritative("原来的搜索扩展词清空", refs)
    args = decision.prepare(search(dialogue=sourced(query_terms=None))).arguments
    assert "query_terms" not in decision.constraints
    assert "query_terms" not in args
    assert decision.metadata_schema()["properties"]["updates"]["properties"]["query_terms"][
        "type"
    ] == "null"


def test_legacy_schema_and_validation_never_enable_evidence_source() -> None:
    decision = DialogueDecision("只有200元买这一件", "shopping", office(), shopping_v2=True)
    assert "evidence_source" not in decision.metadata_schema()["properties"]
    with pytest.raises(ValueError):
        decision.validate_metadata(sourced(max_price_minor=20000))
