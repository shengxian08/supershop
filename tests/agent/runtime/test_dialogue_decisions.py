# ruff: noqa: RUF001
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object, to_mutable_json_object


def request(**args: object) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call_id="query", name="search_products_filtered", arguments=to_json_object(args)
    )


def test_broad_browse_clears_previous_category_and_lists_out_of_stock() -> None:
    decision = DialogueDecision(
        "看看有哪些商品是在售的？",
        "shopping",
        SessionReferences(
            selected_constraints={
                "product_type": "headphones",
                "wearing_style": "in_ear",
                "max_price_minor": 20000,
                "currency": "CNY",
            }
        ),
    )
    actual = decision.prepare(request(query="耳机", wearing_style="in_ear", available_only=True))
    assert decision.intent == "browse_catalog"
    assert to_mutable_json_object(actual.arguments) == {"query": "", "available_only": False}


def test_followup_query_cannot_silently_drop_wearing_style_and_budget() -> None:
    decision = DialogueDecision(
        "你给我推荐一款",
        "shopping",
        SessionReferences(
            selected_constraints={
                "product_type": "headphones",
                "wearing_style": "in_ear",
                "max_price_minor": 30000,
                "currency": "CNY",
            }
        ),
    )
    actual = decision.prepare(request(query="耳机", wearing_style=None, max_price_minor=None))
    args = to_mutable_json_object(actual.arguments)
    assert args["wearing_style"] == "in_ear" and args["max_price_minor"] == 30000


def test_keyboard_discovery_uses_public_name_without_claiming_unknown_specifications() -> None:
    decision = DialogueDecision(
        "现在我想买一个键盘，有什么推荐吗？", "shopping", SessionReferences()
    )
    actual = decision.prepare(request(query="keyboard", product_type="keyboard"))
    args = to_mutable_json_object(actual.arguments)
    assert args["query"] == "键盘" and "product_type" not in args
    assert decision.constraints["product_type"] == "keyboard"


def test_switch_category_keeps_budget_but_clears_headphone_facets() -> None:
    decision = DialogueDecision(
        "换成键盘吧",
        "shopping",
        SessionReferences(
            selected_constraints={
                "product_type": "headphones",
                "wearing_style": "in_ear",
                "min_battery_hours": 24,
                "max_price_minor": 50000,
                "currency": "CNY",
            }
        ),
    )
    args = to_mutable_json_object(decision.prepare(request(query="键盘")).arguments)
    assert (
        args["max_price_minor"] == 50000
        and "wearing_style" not in args
        and "min_battery_hours" not in args
    )


def test_dialogue_metadata_is_stripped_and_requires_user_evidence() -> None:
    decision = DialogueDecision("预算改成300元", "shopping", SessionReferences())
    args = to_mutable_json_object(
        decision.prepare(
            request(
                query="耳机",
                dialogue={
                    "intent": "recommend",
                    "updates": {"max_price_minor": 30000},
                    "evidence": {"max_price_minor": "300元"},
                },
            )
        ).arguments
    )
    assert "dialogue" not in args and args["max_price_minor"] == 30000
    with pytest.raises(ValueError):
        decision.prepare(
            request(
                dialogue={
                    "updates": {"wearing_style": "over_ear"},
                    "evidence": {"wearing_style": "头戴式"},
                }
            )
        )


def test_named_details_preserve_explicit_selection_without_buy_authorization() -> None:
    product = UUID("2fe8b1fe-54b2-513c-beba-b6a9cccd9346")
    decision = DialogueDecision(f"查看商品 {product} 的详情。", "shopping", SessionReferences())
    assert decision.intent == "product_detail" and not decision.explicit_selection


def test_weight_battery_and_currency_requirements_are_preserved_without_metadata() -> None:
    decision = DialogueDecision(
        "帮我选头戴耳机，人民币预算350元，不超过250克，续航至少30小时",
        "shopping",
        SessionReferences(),
    )
    args = to_mutable_json_object(decision.prepare(request(query="耳机")).arguments)
    assert (
        args["max_price_minor"] == 35000
        and args["max_weight_g"] == 250
        and args["min_battery_hours"] == 30
    )


def test_non_cny_budget_does_not_silently_become_cny() -> None:
    decision = DialogueDecision("推荐键盘，预算USD 300", "shopping", SessionReferences())
    args = to_mutable_json_object(decision.prepare(request(query="keyboard")).arguments)
    assert args["currency"] == "USD" and args["max_price_minor"] == 30000


def test_clearing_a_wearing_constraint_requires_relevant_evidence() -> None:
    decision = DialogueDecision("推荐一款耳机", "shopping", SessionReferences())
    with pytest.raises(ValueError):
        decision.prepare(
            request(
                dialogue={
                    "updates": {"wearing_style": "over_ear"},
                    "evidence": {"wearing_style": "推荐一款耳机"},
                }
            )
        )


def test_tentative_office_scenario_is_a_preference_not_missing_specification_filter() -> None:
    decision = DialogueDecision("推荐键盘，先按办公场景考虑", "shopping", SessionReferences())
    arguments = to_mutable_json_object(decision.prepare(request(query="键盘")).arguments)
    assert decision.constraints["use_case"] == "office" and "use_case" not in arguments
    assert "product_type" not in arguments


def test_reason_followup_requeries_the_selected_order_number_not_a_guessed_id() -> None:
    decision = DialogueDecision(
        "商品损坏",
        "aftersales",
        SessionReferences(selected_order_no="ORDER-1", pending_question="reason"),
    )
    requested = ToolCallRequest(
        tool_call_id="context",
        name="get_aftersales_context",
        arguments={"order_id": "d3000000-0000-4000-8000-000000000002"},
    )
    prepared = decision.prepare(requested)
    assert to_mutable_json_object(prepared.arguments) == {"order_no": "ORDER-1"}
    assert not decision.needs_order_selection(prepared, ())


def test_model_can_choose_action_when_current_message_has_no_explicit_action() -> None:
    decision = DialogueDecision("这两款有什么差别？", "shopping", SessionReferences())
    decision.prepare(request(dialogue={"intent": "compare"}))
    assert decision.intent == "compare"


def test_public_brand_query_is_not_replaced_by_a_generic_category() -> None:
    decision = DialogueDecision("推荐青岚耳机", "shopping", SessionReferences())
    assert (
        to_mutable_json_object(decision.prepare(request(query="青岚")).arguments)["query"] == "青岚"
    )


def test_english_order_lookup_keeps_the_query_intent() -> None:
    assert (
        DialogueDecision("order 10086?", "aftersales", SessionReferences()).intent == "order_lookup"
    )


def test_weight_upper_limit_is_not_interpreted_as_a_price_budget() -> None:
    decision = DialogueDecision("推荐耳机，重量不超过250克", "shopping", SessionReferences())
    assert (
        "max_price_minor" not in decision.constraints
        and decision.constraints["max_weight_g"] == 250
    )


@pytest.mark.parametrize(
    ("message", "intent"),
    [
        ("查询我的订单与物流", "tracking"),
        ("查看订单 ORDER-1 的详情", "order_lookup"),
        ("我想申请退款", "aftersale_request"),
        ("查看订单 ORDER-1 的退款状态", "order_lookup"),
    ],
)
def test_order_intents_distinguish_query_from_application(message: str, intent: str) -> None:
    assert DialogueDecision(message, "aftersales", SessionReferences()).intent == intent
