# ruff: noqa: RUF001
"""Constraint regressions isolated from the live replay and model provider."""

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object


def search(**values: object) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call_id="s", name="search_products_filtered", arguments=to_json_object(values)
    )


def office() -> SessionReferences:
    return SessionReferences(
        selected_task="shopping",
        selected_constraints={"use_case": "office", "currency": "CNY", "max_price_minor": 50000},
        preference_fields=("use_case",),
    )


@pytest.mark.parametrize("text", [
    "想给每天写文档、做表格的工位添两样东西，帮我挑挑",
    "我每天主要在会议室整理资料", "经常在城际列车上处理报表",
])
def test_current_semantic_evidence_can_set_soft_purpose(text: str) -> None:
    decision = DialogueDecision(text, "shopping", SessionReferences(), shopping_v2=True)
    args = decision.prepare(search(query="", dialogue={
        "updates": {"use_case": "office"}, "evidence": {"use_case": text},
    })).arguments
    assert decision.constraints["use_case"] == "office"
    assert decision.preference_fields == {"use_case"}
    assert args["preferred_use_case"] == "office" and "use_case" not in args


def test_category_change_keeps_general_purpose_and_exclusions() -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}),
        "product_type": "headphones", "wearing_style": "in_ear", "exclude_terms": ["音箱"],
    }})
    decision = DialogueDecision("换成键盘吧", "shopping", refs, shopping_v2=True)
    args = decision.prepare(search(query="键盘")).arguments
    assert args["preferred_use_case"] == "office" and "use_case" not in args
    assert args["exclude_terms"] == ("音箱",)
    assert "wearing_style" not in args and args["max_price_minor"] == 50000


@pytest.mark.parametrize("text", ["不要耳机，也别推荐音箱，重新给三件", "排除耳机和音箱"])
def test_negative_category_mentions_are_exclusions_not_selection(text: str) -> None:
    decision = DialogueDecision(text, "shopping", office(), shopping_v2=True)
    assert "product_type" not in decision.constraints
    excluded = decision.constraints["exclude_terms"]
    assert isinstance(excluded, (list, tuple)) and set(excluded) == {"耳机", "音箱"}
    assert decision.preference_fields == {"use_case"}


def test_same_exclusion_metadata_accepts_json_sequence_representation() -> None:
    decision = DialogueDecision("不要耳机", "shopping", office(), shopping_v2=True)
    result = decision.prepare(search(query="", dialogue={
        "updates": {"exclude_terms": ["耳机"]}, "evidence": {"exclude_terms": "不要耳机"},
    }))
    assert result.arguments["exclude_terms"] == ("耳机",)


@pytest.mark.parametrize("updates,evidence", [
    ({"product_type": "speaker"}, {"product_type": "音箱"}),
    ({"exclude_terms": []}, {"exclude_terms": "不要耳机，也别推荐音箱"}),
    ({"max_price_minor": 90000}, {"max_price_minor": "每件最多200元"}),
    ({"preferred_use_case": "gaming"}, {"preferred_use_case": "每件最多200元"}),
])
def test_model_metadata_cannot_override_explicit_constraints(
    updates: dict[str, object], evidence: dict[str, str],
) -> None:
    decision = DialogueDecision(
        "不要耳机，也别推荐音箱，每件最多200元，必须办公", "shopping", office(), shopping_v2=True,
    )
    before = dict(decision.constraints)
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={"updates": updates, "evidence": evidence}))
    assert decision.constraints == before


@pytest.mark.parametrize("text", ["预算改成每件200元以内", "每件价格上限200元", "单价最多200元"])
def test_explicit_price_limit_survives_model_query(text: str) -> None:
    decision = DialogueDecision(text, "shopping", office(), shopping_v2=True)
    assert decision.prepare(search(max_price_minor=50000)).arguments["max_price_minor"] == 20000


@pytest.mark.parametrize("text", [
    "你挑的这两样对上班有什么帮助？", "这几件能帮我做什么？", "说说刚才那些选择的原因",
])
def test_followup_benefit_questions_explain_prior_selection(text: str) -> None:
    assert DialogueDecision(text, "shopping", office(), shopping_v2=True).intent == (
        "explain_recommendation"
    )


@pytest.mark.parametrize("text", ["我要原来那三款中第二款的详细介绍", "把第二款具体介绍一下"])
def test_requests_for_product_introduction_are_details(text: str) -> None:
    assert DialogueDecision(text, "shopping", office(), shopping_v2=True).intent == "product_detail"


def test_unknown_partial_outcome_preserves_soft_purpose() -> None:
    result = project_references(office(), Presentation(blocks=(TaskOutcomeBlock(data=TaskOutcome(
        task_mode="shopping", intent="recommend", outcome="unknown",
        constraints={"max_price_minor": 20000, "currency": "CNY"},
    )),)))
    assert result.preference_fields == ("use_case",)
    assert result.selected_constraints and result.selected_constraints["use_case"] == "office"
    assert result.selected_constraints["max_price_minor"] == 20000


def test_explicit_hard_purpose_outcome_can_clear_preference_even_when_unknown() -> None:
    result = project_references(office(), Presentation(blocks=(TaskOutcomeBlock(data=TaskOutcome(
        task_mode="shopping", intent="recommend", outcome="unknown",
        constraints={"use_case": "office"}, preference_fields=(),
    )),)))
    assert result.preference_fields == ()


def test_explicit_catalog_reset_clears_preference() -> None:
    result = project_references(office(), Presentation(blocks=(TaskOutcomeBlock(data=TaskOutcome(
        task_mode="shopping", intent="browse_catalog", outcome="unknown", constraints={},
    )),)))
    assert not result.preference_fields and not result.selected_constraints


@pytest.mark.parametrize("text", ["不是用来办公", "不需要办公用品", "不要办公设备"])
def test_clipped_model_evidence_cannot_reverse_negated_purpose(text: str) -> None:
    decision = DialogueDecision(text, "shopping", SessionReferences(), shopping_v2=True)
    assert decision.constraints.get("use_case") != "office"
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={
            "updates": {"use_case": "office"}, "evidence": {"use_case": "办公"},
        }))


def test_supported_metadata_intent_handles_unlisted_paraphrase() -> None:
    decision = DialogueDecision("展开说说刚才那个选择", "shopping", office(), shopping_v2=True)
    decision.prepare(search(dialogue={"intent": "explain_recommendation"}))
    assert decision.intent == "explain_recommendation"


def test_semantic_purpose_remains_opt_in_for_legacy_runtime() -> None:
    decision = DialogueDecision("每天在工位写材料", "shopping", SessionReferences())
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={
            "updates": {"use_case": "office"}, "evidence": {"use_case": "每天在工位写材料"},
        }))


def test_metadata_preference_alias_does_not_weaken_explicit_hard_purpose() -> None:
    decision = DialogueDecision("必须办公", "shopping", office(), shopping_v2=True)
    args = decision.prepare(search(dialogue={
        "updates": {"preferred_use_case": "office"},
        "evidence": {"preferred_use_case": "办公"},
    })).arguments
    assert args["use_case"] == "office" and not decision.preference_fields


@pytest.mark.parametrize("message", [
    "预算限制取消，耳机还是不要，推荐三件",
    "预算上限取消，耳机仍然不需要，帮我选三件",
    "不限制预算了，耳机先不考虑，推荐三款",
    "取消预算，耳机就不要了，推荐三件",
])
def test_cancel_budget_and_postposed_exclusion_keep_general_purpose(message: str) -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "min_price_minor": 1000,
        "product_type": "headphones", "wearing_style": "over_ear", "query": "青岚耳机",
        "exclude_terms": ["音箱"],
    }})
    decision = DialogueDecision(message, "shopping", refs, shopping_v2=True)
    for field in ("min_price_minor", "max_price_minor", "product_type", "wearing_style", "query"):
        assert field not in decision.constraints
    assert decision.constraints["use_case"] == "office"
    assert decision.preference_fields == {"use_case"}
    excluded = decision.constraints["exclude_terms"]
    assert isinstance(excluded, (list, tuple)) and set(excluded) == {"耳机", "音箱"}
    args = decision.prepare(search(
        query="耳机", product_type="headphones", min_price_minor=1000, max_price_minor=50000,
    )).arguments
    assert not args.get("query") and not args.get("product_type")
    assert not args.get("max_price_minor") and not args.get("min_price_minor")
    assert args["preferred_use_case"] == "office"


@pytest.mark.parametrize("phrase", ["耳机不要", "耳机和音箱仍然不需要", "耳机就不想要了"])
def test_postposed_exclusion_does_not_select_negative_category(phrase: str) -> None:
    decision = DialogueDecision(phrase, "shopping", office(), shopping_v2=True)
    assert "product_type" not in decision.constraints
    assert "耳机" in str(decision.constraints["exclude_terms"])


@pytest.mark.parametrize("message", ["不是不要耳机", "并非不需要耳机", "耳机不是不要"])
def test_double_negation_does_not_create_a_hard_exclusion_or_selection(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert "exclude_terms" not in decision.constraints
    assert "product_type" not in decision.constraints


@pytest.mark.parametrize("message", ["耳机还是要的", "仍然需要耳机", "不要取消预算，推荐耳机"])
def test_affirmative_categories_and_negated_budget_cancellation_are_preserved(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert decision.constraints["product_type"] == "headphones"
    assert decision.constraints["max_price_minor"] == 50000
    assert "耳机" not in str(decision.constraints.get("exclude_terms", []))


@pytest.mark.parametrize("key,value,evidence", [
    ("max_price_minor", 20000, "200元"),
    ("product_type", "headphones", "耳机"),
])
def test_clipped_metadata_cannot_restore_cancelled_budget_or_excluded_category(
    key: str, value: object, evidence: str,
) -> None:
    decision = DialogueDecision(
        "之前200元的预算限制取消，耳机还是不要，推荐三件", "shopping", office(), shopping_v2=True,
    )
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={"updates": {key: value}, "evidence": {key: evidence}}))
    assert "max_price_minor" not in decision.constraints
    assert "product_type" not in decision.constraints


@pytest.mark.parametrize("message", [
    "这三款分别有什么理由？", "另外两件别动", "请别动", "别改", "别换",
    "别解释", "不要重新选", "别比较", "先别调整", "请分别说明", "它们有什么区别？",
    "告诉我类别", "识别一下", "有哪些特别之处", "这几款的差别是什么", "个别有哪些问题",
])
def test_explanations_and_action_negation_do_not_change_saved_constraints(message: str) -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "exclude_terms": ["花瓶"],
    }})
    decision = DialogueDecision(message, "shopping", refs, shopping_v2=True)
    assert decision.constraints == refs.selected_constraints
    assert decision.preference_fields == {"use_case"}
    assert not decision.explicit_constraint_change


@pytest.mark.parametrize("message,term", [
    ("别推荐耳机", "耳机"), ("也别选音箱", "音箱"), ("你先别推荐杯子", "杯"),
    ("请别推荐香薰", "香氛"), ("别再考虑耳机", "耳机"),
    ("耳机还是不要", "耳机"), ("杯子就不要了", "杯"),
])
def test_genuine_negative_category_imperatives_preserve_exclusions(message: str, term: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert decision.constraints["exclude_terms"] == [term]
    assert "product_type" not in decision.constraints


@pytest.mark.parametrize("message", ["特别推荐耳机", "分别推荐耳机", "识别耳机类别"])
def test_bie_inside_lexical_word_does_not_hide_positive_category(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert "exclude_terms" not in decision.constraints
    assert decision.constraints["product_type"] == "headphones"


@pytest.mark.parametrize("name", ["动圈耳机", "动铁耳机", "改装键盘", "说明书"])
def test_product_names_starting_with_action_characters_remain_hard_exclusions(name: str) -> None:
    from ecommerce_agent.presentation.dialogue_answers import _eligible

    decision = DialogueDecision(f"不要{name}，推荐一款", "shopping", office(), shopping_v2=True)
    assert decision.constraints["exclude_terms"] == [name]
    args = decision.prepare(search(query="")).arguments
    assert args["exclude_terms"] == (name,)
    product = {"name": name, "available": 5, "currency": "CNY", "price_minor": 10000}
    assert not _eligible(product, decision.constraints, ("use_case",))
    assert _eligible(
        {**product, "name": "普通桌面用品"}, decision.constraints, ("use_case",),
    )


@pytest.mark.parametrize("text", [
    "不要按符合条件推荐", "不要按照配置要求推荐", "别按已验证的商品介绍",
    "别动其他不变", "不要重新选", "别动这几件", "别解释一下", "别改现有选择",
])
def test_negated_action_phrases_preserve_existing_constraints(text: str) -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "required_features": ["静音"],
        "exclude_terms": ["杯"],
    }})
    decision = DialogueDecision(text, "shopping", refs, shopping_v2=True)
    assert decision.constraints == refs.selected_constraints
    assert not decision.explicit_constraint_change
