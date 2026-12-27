# ruff: noqa: RUF001
"""V2 semantic decisions, rather than fallback language parsing, own state changes."""

import json
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.tools.contracts import ToolCallRequest
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_replay_constraints import office, search
from tests.agent.runtime.test_runtime import RUN_ID


def authoritative(message: str, refs: SessionReferences | None = None) -> DialogueDecision:
    decision = DialogueDecision(message, "shopping", refs or office(), shopping_v2=True)
    decision.activate_semantic_authority()
    return decision


def metadata(message: str, **updates: object) -> dict[str, object]:
    return {"intent": "revise_recommendation", "updates": updates,
            "evidence": dict.fromkeys(updates, message)}


def test_activation_restores_verified_prior_instead_of_regex_guesses() -> None:
    decision = authoritative("不要另挑，也不要多给；入耳款不用列")
    assert decision.constraints == dict(office().selected_constraints or {})
    assert decision.intent is None
    assert not decision.explicit_constraint_change
    assert not decision.semantic_confirmed


def test_activation_preserves_trusted_ui_price_even_when_text_parser_clears_it() -> None:
    decision = DialogueDecision(
        "重新开始", "shopping", office(), shopping_v2=True,
        ui_context=UiContext(page="shop", filters={"max_price": "280", "currency": "CNY"}),
    )
    decision.activate_semantic_authority()
    assert decision.constraints["max_price_minor"] == 28000
    assert not decision.reset


def test_semantic_baseline_does_not_reparse_an_old_workflow_goal_into_hard_limits() -> None:
    decision = DialogueDecision(
        "接着看", "shopping", office(), shopping_v2=True,
        workflow_goal="预算九百元，推荐入耳耳机",
    )
    decision.activate_semantic_authority()
    assert decision.constraints == dict(office().selected_constraints or {})
    assert decision.preference_fields == {"use_case"}


@pytest.mark.parametrize("message,amount", [
    ("单件最高450", 45000), ("限额降为350", 35000), ("预算封到二百七十元", 27000),
    ("别超过四百元", 40000), ("沿用上一件买的120元作为限额", 12000),
])
def test_semantic_money_is_grounded_without_requiring_recognized_change_verbs(
    message: str, amount: int,
) -> None:
    decision = authoritative(message)
    args = decision.prepare(search(dialogue=metadata(message, max_price_minor=amount))).arguments
    assert args["max_price_minor"] == amount
    assert decision.semantic_confirmed


def test_semantic_null_removal_uses_current_quote_without_lexical_removal_gate() -> None:
    message = "价格上限撤掉"
    decision = authoritative(message)
    args = decision.prepare(search(
        max_price_minor=50000, dialogue=metadata(message, max_price_minor=None),
    )).arguments
    assert "max_price_minor" not in args
    assert "max_price_minor" not in decision.constraints


def test_semantic_negative_style_does_not_inherit_a_positive_regex_style() -> None:
    message = "入耳款不用列"
    decision = authoritative(message)
    decision.prepare(search(dialogue=metadata(message, excluded_wearing_styles=["in_ear"])))
    assert "wearing_style" not in decision.constraints
    assert decision.constraints["excluded_wearing_styles"] == ["in_ear"]


def test_first_tool_requires_a_complete_semantic_decision_and_fails_closed() -> None:
    decision = authoritative("接着看")
    payloads: tuple[dict[str, object] | None, ...] = (
        None, {}, {"updates": {}, "evidence": {}}, {"intent": "recommend"},
    )
    for payload in payloads:
        with pytest.raises(ValueError):
            decision.prepare(search(**({"dialogue": payload} if payload is not None else {})))
        assert not decision.semantic_confirmed
        assert decision.constraints == dict(office().selected_constraints or {})


def test_semantic_intent_is_not_vetoed_by_the_old_why_hint() -> None:
    message = "补成三样给一句依据"
    decision = authoritative(message)
    decision.prepare(search(dialogue=metadata(message)))
    assert decision.intent == "revise_recommendation"


def test_unrecognized_hard_requirement_is_preserved_outside_search_arguments() -> None:
    message = "必须附有指定实验室的过敏原检测报告"
    decision = authoritative(message)
    args = decision.prepare(search(dialogue=metadata(
        message, required_features=["指定实验室的过敏原检测报告"],
    ))).arguments
    assert decision.constraints["required_features"] == ["指定实验室的过敏原检测报告"]
    assert "required_features" not in args


def test_list_updates_add_and_selective_removal_has_its_own_quoted_contract() -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "exclude_terms": ["耳机", "音箱"],
    }})
    message = "耳机移出禁选名单；杯子也不列入"
    decision = authoritative(message, refs)
    decision.prepare(search(dialogue={
        **metadata(message, exclude_terms=["杯"]),
        "remove_items": {"exclude_terms": ["耳机"]},
        "removal_evidence": {"exclude_terms": "耳机移出禁选名单"},
    }))
    assert decision.constraints["exclude_terms"] == ["音箱", "杯"]


def test_list_subset_is_additive_and_cannot_silently_drop_prior_items() -> None:
    refs = office().model_copy(update={"selected_constraints": {
        "exclude_terms": ["耳机", "音箱"],
    }})
    decision = authoritative("杯子也不要", refs)
    decision.prepare(search(dialogue=metadata("杯子也不要", exclude_terms=["杯"])))
    assert decision.constraints["exclude_terms"] == ["耳机", "音箱", "杯"]


@pytest.mark.parametrize("updates", [
    {"max_weight_g": 250}, {"max_price_minor": 26000},
    {"min_battery_hours": 30}, {"noise_cancelling": 1},
    {"wearing_style": "over_ear", "excluded_wearing_styles": ["over_ear"]},
])
def test_numeric_type_and_state_contradictions_roll_back_the_whole_decision(
    updates: dict[str, object],
) -> None:
    message = "至少250克，每件260元以上，最多30小时，入耳"
    decision = authoritative(message)
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue=metadata(message, **updates)))
    assert not decision.semantic_confirmed
    assert decision.intent is None
    assert decision.constraints == dict(office().selected_constraints or {})


def test_invalid_tool_arguments_roll_back_a_successful_metadata_update() -> None:
    decision = authoritative("价格上限撤掉")
    with pytest.raises(ValueError):
        decision.prepare(search(unexpected=True, dialogue=metadata(
            "价格上限撤掉", max_price_minor=None,
        )))
    assert not decision.semantic_confirmed
    assert not decision.removed_constraints
    assert not decision.explicit_constraint_change
    assert decision.constraints["max_price_minor"] == 50000


def test_first_no_tool_final_requires_the_same_semantic_contract() -> None:
    decision = authoritative("我已经说过哪些限制？")
    with pytest.raises(ValueError):
        decision.accept_answer_metadata({"intent": "recommend", "outcome": "unknown"})
    decision.accept_answer_metadata({"dialogue": {
        "intent": "recommend", "updates": {}, "evidence": {},
        "answer_scope": "constraints",
    }})
    assert decision.semantic_confirmed
    assert decision.answer_scope == "constraints"
    assert decision.intent == "recommend"


def test_use_case_hard_requirement_and_preferred_use_case_are_distinct() -> None:
    message = "用途必须明确标注办公"
    decision = authoritative(message, SessionReferences())
    decision.prepare(search(dialogue=metadata(message, use_case="office")))
    assert "use_case" not in decision.preference_fields
    soft = authoritative("平时在书桌工作", SessionReferences())
    args = soft.prepare(search(dialogue=metadata(
        "平时在书桌工作", preferred_use_case="office",
    ))).arguments
    assert soft.preference_fields == {"use_case"}
    assert args["preferred_use_case"] == "office" and "use_case" not in args


def test_context_requires_nonnull_complete_dialogue_until_confirmed() -> None:
    state = AgentRunState(
        run_id=RUN_ID, user_message="给两件并说明理由", task_mode="shopping", shopping_v2=True,
    )
    state.dialogue = authoritative(state.user_message)
    tool = StubTool("search_products_filtered").definition
    first = json.loads(
        ContextBuilder().build(state, (tool,)).tools[0].model_dump_json()
    )["input_schema"]
    assert "dialogue" in first["required"]
    semantic = first["properties"]["dialogue"]
    assert set(semantic["required"]) == {"intent", "updates", "evidence"}
    assert "anyOf" not in semantic["properties"]["intent"]
    state.dialogue.validate_metadata(metadata(state.user_message))
    later = json.loads(
        ContextBuilder().build(state, (tool,)).tools[0].model_dump_json()
    )["input_schema"]
    assert "dialogue" not in later.get("required", ())


@pytest.mark.parametrize("payload", [
    {"updates": {"required_features": ["x"] * 11}, "evidence": {"required_features": "条件"}},
    {"remove_items": {"exclude_terms": ["耳机"]}},
    {"remove_items": {"max_price_minor": ["500"]}, "removal_evidence": {"max_price_minor": "条件"}},
    {"updates": {"max_price_minor": None}, "evidence": {"max_price_minor": "未说过"}},
    {"updates": {"max_price_minor": 20000, "currency": "USD"},
     "evidence": {"max_price_minor": "条件200元", "currency": "条件200元"}},
])
def test_invalid_semantic_delta_cannot_partially_confirm_or_mutate(
    payload: dict[str, object],
) -> None:
    decision = authoritative("条件200元")
    with pytest.raises(ValueError):
        decision.validate_metadata({**metadata("条件200元"), **payload})
    assert decision.constraints == dict(office().selected_constraints or {})
    assert not decision.semantic_confirmed
    assert decision.intent is None


def test_final_metadata_failure_preserves_a_confirmed_decision() -> None:
    decision = authoritative("把价格上限变成三百元")
    decision.prepare(search(dialogue=metadata("把价格上限变成三百元", max_price_minor=30000)))
    with pytest.raises(ValueError):
        decision.accept_answer_metadata({"dialogue": {
            "intent": "compare", "answer_scope": "constraints",
            "updates": {"max_price_minor": 90000},
            "evidence": {"max_price_minor": "把价格上限变成三百元"},
        }})
    assert decision.intent == "revise_recommendation"
    assert decision.constraints["max_price_minor"] == 30000
    assert decision.semantic_confirmed and decision.answer_scope is None


@pytest.mark.parametrize("message,amount", [
    ("单件300g", 30000), ("单件300毫安", 30000), ("预算买300件", 30000),
    ("单件2个装价格350", 200),
])
def test_unitless_money_never_borrows_a_quantity_or_another_measurement(
    message: str, amount: int,
) -> None:
    decision = authoritative(message)
    with pytest.raises(ValueError):
        decision.validate_metadata(metadata(message, max_price_minor=amount))
    assert decision.constraints["max_price_minor"] == 50000


@pytest.mark.parametrize("kind", [None, "speaker"])
def test_category_delta_preserves_every_unmentioned_hard_requirement(kind: str | None) -> None:
    prior = {"product_type": "headphones", "max_weight_g": 250, "min_battery_hours": 20}
    refs = office().model_copy(update={"selected_constraints": prior})
    decision = authoritative("调整品类，重量和续航限制不变", refs)
    decision.validate_metadata(metadata("调整品类，重量和续航限制不变", product_type=kind))
    assert decision.constraints["max_weight_g"] == 250
    assert decision.constraints["min_battery_hours"] == 20


@pytest.mark.parametrize("value", [None, "travel"])
def test_soft_purpose_delta_cannot_delete_or_overwrite_inherited_hard_purpose(
    value: str | None,
) -> None:
    refs = office().model_copy(update={
        "selected_constraints": {"use_case": "office"}, "preference_fields": (),
    })
    message = "必须标注办公仍保留，另外的出行偏好调整"
    decision = authoritative(message, refs)
    if value is None:
        decision.validate_metadata(metadata(message, preferred_use_case=value))
    else:
        with pytest.raises(ValueError):
            decision.validate_metadata(metadata(message, preferred_use_case=value))
    assert decision.constraints == {"use_case": "office"}
    assert not decision.preference_fields


@pytest.mark.parametrize("updates", [
    {"use_case": None, "preferred_use_case": "home"},
    {"preferred_use_case": "home", "use_case": None},
])
def test_explicit_hard_purpose_removal_then_new_preference_is_one_atomic_delta(
    updates: dict[str, object],
) -> None:
    refs = office().model_copy(update={
        "selected_constraints": {"use_case": "office"}, "preference_fields": (),
    })
    message = "取消办公标注硬要求，平时在家用"
    decision = authoritative(message, refs)
    decision.validate_metadata(metadata(message, **updates))
    assert decision.constraints == {"use_case": "home"}
    assert decision.preference_fields == {"use_case"}


def test_each_price_bound_binds_its_own_number_in_one_clause() -> None:
    message = "价格至少200元最多300元"
    decision = authoritative(message)
    decision.validate_metadata(metadata(message, min_price_minor=20000, max_price_minor=30000))
    assert decision.constraints["min_price_minor"] == 20000
    assert decision.constraints["max_price_minor"] == 30000


def test_postfixed_price_cap_does_not_become_a_battery_upper_bound() -> None:
    message = "价格200元封顶且续航至少30小时"
    decision = authoritative(message)
    decision.validate_metadata(metadata(message, max_price_minor=20000, min_battery_hours=30))
    assert decision.constraints["max_price_minor"] == 20000
    assert decision.constraints["min_battery_hours"] == 30
    wrong = authoritative(message)
    with pytest.raises(ValueError):
        wrong.validate_metadata(metadata(message, min_price_minor=20000))


@pytest.mark.parametrize("message", [
    "价格至少200元最多300元", "价格至少200元且重量最多250克",
])
def test_price_limit_cannot_borrow_the_direction_of_another_amount_or_dimension(
    message: str,
) -> None:
    decision = authoritative(message)
    with pytest.raises(ValueError):
        decision.validate_metadata(metadata(message, max_price_minor=20000))
    assert decision.constraints["max_price_minor"] == 50000


def test_negated_selection_ordinal_cannot_replace_the_semantically_chosen_detail_id() -> None:
    first, second = UUID(int=1), UUID(int=2)
    refs = SessionReferences(candidate_product_ids=(first, second))
    decision = authoritative("不要选第二款，查看第一款详情", refs)
    prepared = decision.prepare(ToolCallRequest(
        tool_call_id="detail", name="get_product_detail", arguments={
            "product_id": str(first),
            "dialogue": {"intent": "product_detail", "updates": {}, "evidence": {}},
        },
    ))
    assert prepared.arguments["product_id"] == str(first)
    assert not decision.explicit_selection


@pytest.mark.parametrize("query", [None, "键盘"])
def test_current_quoted_query_delta_can_replace_or_remove_a_trusted_ui_query(
    query: str | None,
) -> None:
    message = "取消耳机搜索词，改看键盘"
    decision = DialogueDecision(
        message, "shopping", SessionReferences(), shopping_v2=True,
        ui_context=UiContext(page="shop", filters={"query": "耳机"}),
    )
    decision.activate_semantic_authority()
    prepared = decision.prepare(search(
        query="键盘", dialogue=metadata(message, query=query, product_type="keyboard"),
    ))
    assert prepared.arguments["query"] == "键盘"
    assert decision.constraints.get("query") != "耳机"


def test_semantic_selection_persists_choice_without_rewriting_the_model_target() -> None:
    first, second = UUID(int=1), UUID(int=2)
    message = "不要选第二款，我选第一款，查看资料"
    decision = authoritative(message, SessionReferences(candidate_product_ids=(first, second)))
    prepared = decision.prepare(ToolCallRequest(
        tool_call_id="detail", name="get_product_detail", arguments={
            "product_id": str(first),
            "dialogue": {"intent": "product_detail", "updates": {},
                         "selection": "select", "evidence": {"selection": "我选第一款"}},
        },
    ))
    assert decision.explicit_selection
    assert prepared.arguments["product_id"] == str(first)
    with pytest.raises(ValueError, match='selection'):
        decision.validate_metadata({
            "selection": "read", "evidence": {"selection": "查看资料"},
        })
    assert decision.explicit_selection


def test_semantic_selection_requires_current_quote_and_rolls_back_on_failure() -> None:
    decision = authoritative("我选第一款，价格二百元以内")
    with pytest.raises(ValueError):
        decision.validate_metadata({**metadata(decision.message), "selection": "select"})
    assert not decision.explicit_selection
    with pytest.raises(ValueError):
        decision.validate_metadata({
            **metadata(decision.message, max_price_minor=90000), "selection": "select",
            "evidence": {"selection": "我选第一款", "max_price_minor": "价格二百元以内"},
        })
    assert not decision.explicit_selection and not decision.semantic_confirmed
