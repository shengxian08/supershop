# ruff: noqa: RUF001
"""Semantic decisions remain bounded by current user evidence and typed hard constraints."""

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from tests.agent.runtime.test_replay_constraints import office, search


@pytest.mark.parametrize("message", [
    "这番挑选是基于什么考虑", "这个对比先不看，讲讲当时怎么想的",
    "那个报价我不关心，展开说说挑选思路",
])
def test_semantic_intent_can_refine_a_regex_guess(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    decision.accept_answer_intent("explain_recommendation")
    assert decision.intent == "explain_recommendation"


@pytest.mark.parametrize("message", ["再推荐2件预算200元", "每件200元以内", "我选第二款"])
def test_semantic_intent_cannot_skip_a_current_explicit_request(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    prior = decision.intent
    decision.accept_answer_intent("explain_recommendation")
    assert decision.intent == prior and prior != "explain_recommendation"


@pytest.mark.parametrize("key,value,evidence", [
    ("max_price_minor", 18000, "只有180元用于买这一件"),
    ("min_price_minor", 12000, "每件起码花120元"),
    ("max_weight_g", 240, "自重收在0.24千克这条线之下"),
    ("min_battery_hours", 36, "每充满一次要能撑过36个小时"),
    ("noise_cancelling", True, "让地铁的轰鸣声被主动压下去"),
    ("wearing_style", "over_ear", "耳廓完全包住的款式"),
    ("product_type", "keyboard", "用于输入文字的外设"),
])
def test_quoted_semantic_updates_can_establish_or_replace_inherited_constraints(
    key: str, value: object, evidence: str,
) -> None:
    decision = DialogueDecision(evidence, "shopping", office(), shopping_v2=True)
    decision.prepare(search(dialogue={"updates": {key: value}, "evidence": {key: evidence}}))
    assert decision.constraints[key] == value


@pytest.mark.parametrize("key,value,evidence", [
    ("max_price_minor", 24000, "单价180元，重量240克"),
    ("max_weight_g", 180, "只有180元用于买这一件"),
    ("min_battery_hours", 36, "每天通勤36分钟"),
    ("max_price_minor", 9900, "没有告诉你价格上限"),
    ("max_weight_g", 240.5, "自重240.5克"),
    ("noise_cancelling", 1, "我需要降低轰鸣声"),
    ("wearing_style", "unbounded", "耳廓完全包住的款式"),
])
def test_semantic_updates_cannot_invent_numbers_units_or_invalid_types(
    key: str, value: object, evidence: str,
) -> None:
    decision = DialogueDecision(evidence, "shopping", office(), shopping_v2=True)
    before = dict(decision.constraints)
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={"updates": {key: value}, "evidence": {key: evidence}}))
    assert decision.constraints == before


@pytest.mark.parametrize("evidence", [
    "不要香薰；经常要在会议室整理资料", "不需要杯子，但每天都要在会议室整理资料",
])
def test_positive_purpose_is_not_rejected_for_unrelated_negation(evidence: str) -> None:
    decision = DialogueDecision(evidence, "shopping", SessionReferences(), shopping_v2=True)
    decision.prepare(search(dialogue={
        "updates": {"use_case": "office"}, "evidence": {"use_case": evidence},
    }))
    assert decision.constraints["use_case"] == "office"
    assert decision.preference_fields == {"use_case"}


@pytest.mark.parametrize("message,amount", [
    ("预算五百元", 50000), ("单件别超三百元", 30000),
    ("每样只能花一百五十元", 15000), ("每种不高于四百元", 40000),
    ("每件二百元以内", 20000),
])
def test_chinese_number_price_caps_have_the_same_hard_units(message: str, amount: int) -> None:
    decision = DialogueDecision(message, "shopping", SessionReferences(), shopping_v2=True)
    assert decision.constraints["max_price_minor"] == amount
    assert decision.constraints["currency"] == "CNY"


@pytest.mark.parametrize("message", ["不用管价格限制", "钱的限制撤销"])
def test_explicit_cancelled_price_limits_do_not_survive(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert "max_price_minor" not in decision.constraints
    assert "max_price_minor" not in decision.prepare(search(max_price_minor=50000)).arguments


@pytest.mark.parametrize("message,terms", [
    ("耳机和音箱都不考虑", ["耳机", "音箱"]),
    ("所有耳机类都排除", ["耳机"]),
    ("排除耳机继续有效", ["耳机"]),
    ("不要声称已经满足认证条件", []),
])
def test_exclusion_grammar_separates_product_terms_from_quantifiers_and_speech_acts(
    message: str, terms: list[str],
) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert decision.constraints.get("exclude_terms", []) == terms
    assert "product_type" not in decision.constraints


@pytest.mark.parametrize("message,intent", [
    ("这两个选择具体怎么对应我的工作场景？", "explain_recommendation"),
    ("说清楚当前各项对我的工作能起什么作用", "explain_recommendation"),
    ("选之前推荐里排首位的那个，展示产品资料", "product_detail"),
    ("第2项换掉", "revise_recommendation"),
    ("中间那件另选", "revise_recommendation"),
    ("缩到2件", "revise_recommendation"),
])
def test_safe_fallback_intent_handles_relational_questions_and_selection_changes(
    message: str, intent: str,
) -> None:
    assert DialogueDecision(message, "shopping", office(), shopping_v2=True).intent == intent


@pytest.mark.parametrize("message,selected", [
    ("选之前推荐里排首位的那个，展示产品资料", True),
    ("查看刚比较清单首位那款详情", False),
])
def test_detail_read_and_explicit_choice_have_separate_selection_flags(
    message: str, selected: bool,
) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert decision.intent == "product_detail"
    assert decision.explicit_selection is selected


@pytest.mark.parametrize("message", [
    "罩耳式耳机，不能用入耳款凑数", "头戴耳机，不需要入耳式", "包耳耳机，不考虑入耳款",
])
def test_negated_style_cannot_replace_the_positive_required_style(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert decision.constraints["wearing_style"] == "over_ear"
    assert decision.constraints["excluded_wearing_styles"] == ["in_ear"]
    decision.prepare(search(dialogue={
        "updates": {"wearing_style": "over_ear"}, "evidence": {"wearing_style": message},
    }))
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={
            "updates": {"wearing_style": "in_ear"}, "evidence": {"wearing_style": "入耳"},
        }))


@pytest.mark.parametrize("key,value,evidence", [
    ("max_weight_g", 240, "自重至少240克"),
    ("min_battery_hours", 36, "最多36小时"),
    ("max_price_minor", 12000, "每件起码花120元"),
    ("min_price_minor", 12000, "每件至多花120元"),
    ("max_weight_g", 240, "旧设备重240克"),
    ("min_battery_hours", 36, "昨天已经工作36小时"),
    ("max_price_minor", 12000, "上一件买的是120元"),
])
def test_semantic_numeric_bound_needs_direction_not_just_a_quoted_number(
    key: str, value: int, evidence: str,
) -> None:
    decision = DialogueDecision(evidence, "shopping", office(), shopping_v2=True)
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={"updates": {key: value}, "evidence": {key: evidence}}))


@pytest.mark.parametrize("message,amount", [
    ("每件只能花一百五十点五元", 15050), ("预算2千元", 200000),
    ("预算二〇〇元", 20000),
])
def test_chinese_decimal_and_mixed_numeric_money_are_normalized(message: str, amount: int) -> None:
    decision = DialogueDecision(message, "shopping", SessionReferences(), shopping_v2=True)
    assert decision.constraints["max_price_minor"] == amount


def test_semantic_exclusion_additions_may_extend_current_explicit_exclusions() -> None:
    message = "不要耳机；任何扩音设备也免了"
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    decision.prepare(search(dialogue={
        "updates": {"exclude_terms": ["耳机", "音箱"]}, "evidence": {"exclude_terms": message},
    }))
    assert decision.constraints["exclude_terms"] == ["耳机", "音箱"]


def test_semantic_category_replacement_drops_inherited_category_only_facets() -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "product_type": "headphones",
        "wearing_style": "over_ear", "min_battery_hours": 36,
    }})
    message = "换成输入文字的外设"
    decision = DialogueDecision(message, "shopping", refs, shopping_v2=True)
    decision.prepare(search(dialogue={
        "updates": {"product_type": "keyboard"}, "evidence": {"product_type": message},
    }))
    assert decision.constraints["product_type"] == "keyboard"
    assert "wearing_style" not in decision.constraints
    assert "min_battery_hours" not in decision.constraints
    assert decision.constraints["max_price_minor"] == 50000


@pytest.mark.parametrize("message", ["不用管价格限制", "钱的限制撤销"])
def test_semantic_removal_aliases_match_explicit_cancellation(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    decision.prepare(search(dialogue={
        "updates": {"max_price_minor": None}, "evidence": {"max_price_minor": message},
    }))
    assert "max_price_minor" not in decision.constraints


@pytest.mark.parametrize("message,styles", [
    ("不需要入耳式", ["in_ear"]), ("别选入耳式", ["in_ear"]),
    ("入耳式不考虑", ["in_ear"]), ("不要入耳和头戴", ["in_ear", "over_ear"]),
])
def test_style_negation_applies_to_the_whole_coordinated_phrase(
    message: str, styles: list[str],
) -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "wearing_style": "in_ear",
    }})
    decision = DialogueDecision(message, "shopping", refs, shopping_v2=True)
    assert "wearing_style" not in decision.constraints
    assert decision.constraints["excluded_wearing_styles"] == styles


def test_double_negation_does_not_create_a_wearing_style_ban() -> None:
    decision = DialogueDecision("不是不要头戴", "shopping", office(), shopping_v2=True)
    assert "wearing_style" not in decision.constraints
    assert "excluded_wearing_styles" not in decision.constraints


@pytest.mark.parametrize("message", ["不要解释耳机", "不需要防水"])
def test_negated_actions_and_features_are_not_product_exclusions(message: str) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    assert not decision.constraints.get("exclude_terms")
    assert not decision.constraints.get("required_features")


@pytest.mark.parametrize("message", ["我有耳机，想买输入文字的设备", "拿键盘替代耳机"])
def test_semantic_category_is_not_blocked_by_incidental_or_replaced_product_mentions(
    message: str,
) -> None:
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    decision.prepare(search(dialogue={
        "updates": {"product_type": "keyboard"}, "evidence": {"product_type": message},
    }))
    assert decision.constraints["product_type"] == "keyboard"


def test_covering_an_ear_is_not_a_bag_category() -> None:
    decision = DialogueDecision("耳廓完全包住的款式", "shopping", office(), shopping_v2=True)
    assert "product_type" not in decision.constraints


@pytest.mark.parametrize("updates", [
    {"product_type": "speaker", "exclude_terms": ["音箱"]},
    {"exclude_terms": ["音箱"], "product_type": "speaker"},
])
def test_semantic_updates_are_consistent_regardless_of_json_property_order(
    updates: dict[str, object],
) -> None:
    message = "避开所有会出声的产品"
    decision = DialogueDecision(message, "shopping", office(), shopping_v2=True)
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={
            "updates": updates, "evidence": dict.fromkeys(updates, message),
        }))


def test_failed_preparation_rolls_back_change_flag_and_removal_state() -> None:
    decision = DialogueDecision(
        "每充满一次要能撑过36个小时", "shopping", office(), shopping_v2=True,
    )
    with pytest.raises(ValueError):
        decision.prepare(search(unexpected=True, dialogue={
            "updates": {"min_battery_hours": 36},
            "evidence": {"min_battery_hours": "每充满一次要能撑过36个小时"},
        }))
    assert not decision.explicit_constraint_change
    decision.accept_answer_intent("explain_recommendation")
    assert decision.intent == "explain_recommendation"


def test_semantic_removal_strips_stale_model_tool_argument() -> None:
    refs = office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "max_weight_g": 200,
    }})
    decision = DialogueDecision("取消重量限制", "shopping", refs, shopping_v2=True)
    args = decision.prepare(search(max_weight_g=200, dialogue={
        "updates": {"max_weight_g": None}, "evidence": {"max_weight_g": "取消重量限制"},
    })).arguments
    assert "max_weight_g" not in args


@pytest.mark.parametrize("field,value", [
    ("max_price_minor", 20000), ("max_weight_g", 250), ("min_battery_hours", 36),
    ("wearing_style", "in_ear"), ("noise_cancelling", True),
    ("excluded_wearing_styles", ["in_ear"]), ("exclude_terms", ["音箱"]),
    ("use_case", "office"),
])
def test_unquoted_model_hard_filters_cannot_bypass_semantic_metadata(
    field: str, value: object,
) -> None:
    decision = DialogueDecision("帮我挑一件", "shopping", SessionReferences(), shopping_v2=True)
    with pytest.raises(ValueError):
        decision.prepare(search(currency="CNY", **{field: value}))
    assert field not in decision.constraints


def test_discovery_arguments_and_saved_hard_limits_need_no_new_metadata() -> None:
    decision = DialogueDecision("再挑一件", "shopping", office(), shopping_v2=True)
    args = decision.prepare(search(
        query="键盘", query_terms=["台灯"], product_type="keyboard", preferred_use_case="office",
        max_price_minor=50000, currency="CNY", available_only=True,
    )).arguments
    assert args["max_price_minor"] == 50000
    assert args["query"] == "键盘" and args["query_terms"] == ("台灯",)


def test_current_explicit_hard_filters_need_no_model_metadata() -> None:
    decision = DialogueDecision(
        "预算二百元，头戴耳机，续航至少36小时", "shopping", SessionReferences(), shopping_v2=True,
    )
    args = decision.prepare(search(
        max_price_minor=20000, currency="CNY", wearing_style="over_ear", min_battery_hours=36,
    )).arguments
    assert args["max_price_minor"] == 20000 and args["min_battery_hours"] == 36


def _excluded_office() -> SessionReferences:
    return office().model_copy(update={"selected_constraints": {
        **dict(office().selected_constraints or {}), "exclude_terms": ["耳机", "音箱"],
    }})


@pytest.mark.parametrize("message", [
    "取消对耳机的排除，音箱仍然不要", "耳机也可以考虑了，音箱依然排除",
    "不再排除耳机，音箱还是不要", "解除耳机的禁选限制，音箱仍然排除",
])
def test_explicit_exclusion_release_preserves_other_bans_and_general_constraints(
    message: str,
) -> None:
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    args = decision.prepare(search(exclude_terms=["耳机", "音箱"], dialogue={
        "updates": {"exclude_terms": ["音箱"]}, "evidence": {"exclude_terms": message},
    })).arguments
    assert decision.constraints["exclude_terms"] == ["音箱"]
    assert args["exclude_terms"] == ("音箱",)
    assert decision.constraints["max_price_minor"] == 50000
    assert decision.constraints["use_case"] == "office"
    assert "product_type" not in decision.constraints


@pytest.mark.parametrize("value", [None, []])
def test_clearing_all_exclusions_requires_and_accepts_explicit_field_cancellation(
    value: object,
) -> None:
    message = "取消所有排除条件"
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    args = decision.prepare(search(exclude_terms=["耳机", "音箱"], dialogue={
        "updates": {"exclude_terms": value}, "evidence": {"exclude_terms": message},
    })).arguments
    assert not decision.constraints.get("exclude_terms")
    assert not args.get("exclude_terms")
    assert decision.constraints["max_price_minor"] == 50000


@pytest.mark.parametrize("message,value,evidence", [
    ("继续推荐", ["音箱"], "继续推荐"), ("继续推荐", [], "继续推荐"),
    ("继续推荐", None, "继续推荐"),
    ("取消对耳机的排除，音箱仍然不要", [], "取消对耳机的排除"),
    ("取消对耳机的排除", ["音箱"], "未说过这句话"),
])
def test_unsupported_or_unquoted_exclusion_deletion_is_rejected(
    message: str, value: object, evidence: str,
) -> None:
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    before = dict(decision.constraints)
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={
            "updates": {"exclude_terms": value}, "evidence": {"exclude_terms": evidence},
        }))
    assert decision.constraints == before


def test_adding_an_exclusion_does_not_drop_unmentioned_existing_bans() -> None:
    message = "杯子也别推荐"
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    decision.prepare(search(dialogue={
        "updates": {"exclude_terms": ["杯"]}, "evidence": {"exclude_terms": message},
    }))
    excluded = decision.constraints["exclude_terms"]
    assert isinstance(excluded, (list, tuple))
    assert set(excluded) == {"耳机", "音箱", "杯"}


@pytest.mark.parametrize("message", ["推荐耳机", "推荐头戴耳机"])
def test_positive_category_does_not_silently_remove_an_existing_exclusion(message: str) -> None:
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    assert decision.constraints["exclude_terms"] == ["耳机", "音箱"]
    args = decision.prepare(search(query="耳机", product_type="headphones")).arguments
    assert not args.get("query") and not args.get("product_type")


def test_explicit_release_allows_a_later_positive_category_selection() -> None:
    message = "取消对耳机的排除，就推荐耳机吧"
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    args = decision.prepare(search(query="耳机", dialogue={
        "updates": {"product_type": "headphones"}, "evidence": {"product_type": "推荐耳机"},
    })).arguments
    assert decision.constraints["exclude_terms"] == ["音箱"]
    assert args["query"] == "耳机"


@pytest.mark.parametrize("message,expected", [
    ("不要耳机，取消对耳机的排除", ["音箱"]),
    ("取消对耳机的排除，耳机还是不要", ["音箱", "耳机"]),
    ("不要耳机，取消所有排除条件", []),
])
def test_exclusion_addition_and_removal_follow_the_users_clause_order(
    message: str, expected: list[str],
) -> None:
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    assert decision.constraints.get("exclude_terms", []) == expected


def test_named_exclusion_cancellation_does_not_authorize_clearing_the_field() -> None:
    message = "取消耳机排除词"
    decision = DialogueDecision(message, "shopping", _excluded_office(), shopping_v2=True)
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={
            "updates": {"exclude_terms": None}, "evidence": {"exclude_terms": message},
        }))


@pytest.mark.parametrize("rejection", [
    "不接受入耳式", "不能接受入耳式", "拒绝入耳式", "入耳式不接受",
])
def test_explicit_wearing_rejection_preserves_requested_over_ear_search(rejection: str) -> None:
    message = f"推荐两款头戴式耳机，每款400元以内，{rejection}"
    decision = DialogueDecision(message, "shopping", SessionReferences(), shopping_v2=True)
    assert decision.constraints["wearing_style"] == "over_ear"
    assert decision.constraints["excluded_wearing_styles"] == ["in_ear"]
    assert decision.constraints["max_price_minor"] == 40000
    args = decision.prepare(search(dialogue={
        "updates": {"wearing_style": "over_ear", "excluded_wearing_styles": ["in_ear"]},
        "evidence": {"wearing_style": "头戴式耳机", "excluded_wearing_styles": rejection},
    })).arguments
    assert args["wearing_style"] == "over_ear"
    assert args["excluded_wearing_styles"] == ("in_ear",)
    assert args["max_price_minor"] == 40000 and args["currency"] == "CNY"
    with pytest.raises(ValueError):
        decision.prepare(search(dialogue={
            "updates": {"wearing_style": "in_ear"}, "evidence": {"wearing_style": "入耳式"},
        }))


@pytest.mark.parametrize("acceptance", ["接受入耳式", "可以接受入耳式", "能接受入耳式"])
def test_positive_wearing_acceptance_is_not_a_style_exclusion(acceptance: str) -> None:
    decision = DialogueDecision(acceptance, "shopping", SessionReferences(), shopping_v2=True)
    assert not decision.constraints.get("excluded_wearing_styles")
    args = decision.prepare(search(dialogue={
        "updates": {"wearing_style": "in_ear"}, "evidence": {"wearing_style": acceptance},
    })).arguments
    assert args["wearing_style"] == "in_ear"


def test_wearing_rejection_does_not_spill_into_a_positive_acceptance_clause() -> None:
    decision = DialogueDecision(
        "不接受头戴式，入耳式可以接受", "shopping", SessionReferences(), shopping_v2=True,
    )
    assert decision.constraints["wearing_style"] == "in_ear"
    assert decision.constraints["excluded_wearing_styles"] == ["over_ear"]


def test_negated_rejection_does_not_create_a_wearing_exclusion() -> None:
    decision = DialogueDecision(
        "不是不接受入耳式", "shopping", SessionReferences(), shopping_v2=True,
    )
    assert not decision.constraints.get("excluded_wearing_styles")
