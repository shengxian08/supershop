# ruff: noqa: RUF001
"""The October 12 conversations must produce useful, grounded customer answers."""

import json
from uuid import UUID

from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object

PRODUCT = "2fe8b1fe-54b2-513c-beba-b6a9cccd9346"


def observation() -> ToolSuccess:
    return ToolSuccess(
        tool_call_id="detail",
        tool_name="get_product_detail",
        output=to_json_object(
            {
                "product_id": PRODUCT,
                "name": "桌面机械键盘",
                "description": "适合桌面工作与书写的键盘。",
                "price_minor": 39900,
                "currency": "CNY",
                "available": 24,
                "specifications": {},
            }
        ),
    )


def envelope(**updates: object) -> str:
    return json.dumps(
        {
            "outcome": "answer",
            "content": "保证免费配送，已经退款。",
            "constraints": {},
            "facts": [
                {"tool_call_id": "detail", "path": "price_minor", "value": 39900},
                {"tool_call_id": "detail", "path": "available", "value": 24},
            ],
            **updates,
        },
        ensure_ascii=False,
    )


def test_recommendation_names_one_product_and_keeps_evidence_and_question() -> None:
    text, block = verify_task_answer(
        "shopping",
        envelope(
            intent="recommend",
            recommended_product_id=PRODUCT,
            recommendation_reasons=[{"tool_call_id": "detail", "path": "price_minor"}],
            next_question="use_case",
        ),
        (observation(),),
        intent="recommend",
    )
    assert "推荐" in text and "桌面机械键盘" in text and "399.00" in text
    assert "办公" in text and "游戏" in text
    assert "免费配送" not in text and "已经退款" not in text
    assert block.data.recommended_product_id == UUID(PRODUCT)


def test_invalid_claim_does_not_erase_valid_price() -> None:
    text, block = verify_task_answer(
        "shopping",
        envelope(
            facts=[
                {"tool_call_id": "detail", "path": "price_minor", "value": 39900},
                {"tool_call_id": "detail", "path": "specifications.battery_hours", "value": 99},
            ]
        ),
        (observation(),),
    )
    assert "399.00" in text and "99 小时" not in text
    assert len(block.data.facts) == 1 and block.data.issues


def test_details_explain_description_and_missing_keyboard_information() -> None:
    text, block = verify_task_answer(
        "shopping", envelope(intent="product_detail"), (observation(),), intent="product_detail"
    )
    assert "适合桌面工作" in text and "轴体" in text and "连接方式" in text
    assert "选择一款" not in text
    assert block.data.intent == "product_detail"


def test_catalog_browse_rejects_irrelevant_headphone_clarification() -> None:
    text, block = verify_task_answer(
        "shopping",
        envelope(outcome="needs_input", facts=[], clarification_fields=["wearing_style"]),
        (),
        intent="browse_catalog",
    )
    assert "入耳式" not in text and "头戴式" not in text
    assert block.data.outcome != "needs_input"


def test_order_lookup_does_not_ask_for_aftersale_reason() -> None:
    result = ToolSuccess(
        tool_call_id="order",
        tool_name="get_order",
        output=to_json_object(
            {
                "order_no": "ORDER-1",
                "status": "paid",
            }
        ),
    )
    text, block = verify_task_answer(
        "aftersales",
        envelope(
            outcome="needs_input",
            facts=[
                {"tool_call_id": "order", "path": "status", "value": "paid"},
            ],
            clarification_fields=["reason"],
        ),
        (result,),
        intent="order_lookup",
    )
    assert "申请售后" not in text and "退款到账" not in text and "原因" not in text
    assert block.data.intent == "order_lookup"


def test_recommend_one_does_not_ask_customer_to_pick_one_again() -> None:
    text, block = verify_task_answer(
        "shopping", envelope(next_question="selection"), (observation(),), intent="recommend"
    )
    assert "继续了解哪一款" not in text and block.data.next_question is None


def test_owned_aftersale_context_does_not_request_the_already_known_order() -> None:
    context = ToolSuccess(
        tool_call_id="context",
        tool_name="get_aftersales_context",
        output=to_json_object({"order_no": "ORDER-1", "status": "paid", "cases": []}),
    )
    text, block = verify_task_answer(
        "aftersales",
        envelope(facts=[{"tool_call_id": "context", "path": "status", "value": "paid"}]),
        (context,),
        intent="order_lookup",
    )
    assert "哪一笔订单" not in text and "未查到" in text
    assert block.data.outcome == "verified"


def test_malformed_final_envelope_can_still_offer_observed_eligible_product() -> None:
    text, block = verify_task_answer(
        "shopping",
        "not valid JSON: 免费配送",
        (observation(),),
        intent="recommend",
        constraints_override={"product_type": "keyboard"},
    )
    assert "先推荐" in text and "399.00" in text and "免费配送" not in text
    assert block.data.recommended_product_id is not None and block.data.issues


def test_headphone_followup_question_is_about_its_use_instead_of_keyboard_gaming() -> None:
    result = ToolSuccess(
        tool_call_id="detail",
        tool_name="get_product_detail",
        output=to_json_object(
            {
                "product_id": PRODUCT,
                "name": "入耳耳机",
                "price_minor": 19900,
                "currency": "CNY",
                "available": 24,
            }
        ),
    )
    text, _ = verify_task_answer(
        "shopping", envelope(facts=[], next_question="use_case"), (result,), intent="recommend"
    )
    assert "通勤" in text and "玩游戏" not in text


def test_empty_filtered_recommendation_asks_one_constraint_without_dropping_it() -> None:
    result = ToolSuccess(
        tool_call_id="search",
        tool_name="search_products_filtered",
        output=to_json_object({"items": [], "has_more": False}),
    )
    text, block = verify_task_answer(
        "shopping",
        envelope(facts=[], outcome="needs_input", clarification_fields=["wearing_style"]),
        (result,),
        intent="recommend",
    )
    assert "没有找到" in text and "放宽" in text
    assert block.data.outcome == "needs_input" and block.data.clarification_fields == (
        "constraints",
    )
