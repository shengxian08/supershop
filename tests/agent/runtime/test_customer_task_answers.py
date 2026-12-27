"""Readable customer answers must stay grounded in observed business facts."""

# ruff: noqa: RUF001

import json
from uuid import uuid4

from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object


def payload(*, fields: list[dict[str, object]], **extra: object) -> str:
    return json.dumps(
        {"outcome": "answer", "content": "已经退款，保证免费配送", "facts": fields, **extra},
        ensure_ascii=False,
    )


def test_customer_price_is_readable_without_exposing_paths_or_unverified_claims() -> None:
    result = ToolSuccess(
        tool_call_id="observed-price",
        tool_name="search_products_filtered",
        output=to_json_object(
            {
                "items": [
                    {
                        "product_id": "sample",
                        "name": "测试耳机",
                        "price_minor": 29900,
                        "currency": "CNY",
                    }
                ]
            }
        ),
    )
    answer, block = verify_task_answer(
        "shopping",
        payload(
            fields=[
                {"tool_call_id": result.tool_call_id, "path": "items.0.price_minor", "value": 29900}
            ]
        ),
        (result,),
    )
    assert "299.00" in answer and "测试耳机" in answer
    assert "items.0" not in answer and "observed-price" not in answer
    assert "已经退款" not in answer and "免费配送" not in answer
    assert block.data.free_text_support == "unverified"
    assert block.data.facts[0].display_value == "299.00 元"
    assert block.data.facts[0].label == "当前售价"


def test_quote_explains_unknown_fees_and_does_not_claim_reservation() -> None:
    result = ToolSuccess(
        tool_call_id="quote",
        tool_name="quote_purchase_plan",
        output=to_json_object(
            {
                "currency": "CNY",
                "subtotal_minor": 597,
                "stock_sufficient": True,
                "total_minor": None,
            }
        ),
    )
    answer, block = verify_task_answer(
        "shopping",
        payload(fields=[{"tool_call_id": "quote", "path": "subtotal_minor", "value": 597}]),
        (result,),
    )
    assert "5.97" in answer and "运费" in answer and "优惠" in answer and "未预留" in answer
    assert block.data.summary and "商品小计" in block.data.summary


def test_price_without_currency_is_not_silently_assumed_to_be_yuan() -> None:
    result = ToolSuccess(
        tool_call_id="a", tool_name="compare_products", output=to_json_object({"price_minor": 597})
    )
    answer, _ = verify_task_answer(
        "shopping",
        payload(fields=[{"tool_call_id": "a", "path": "price_minor", "value": 597}]),
        (result,),
    )
    assert "最小货币单位" in answer and "币种" in answer and "5.97" not in answer


def test_clarification_asks_for_the_missing_wearing_style() -> None:
    answer, block = verify_task_answer(
        "shopping",
        json.dumps(
            {
                "outcome": "needs_input",
                "content": "您更喜欢入耳式还是头戴式？",
                "constraints": {
                    "product_type": "headphones",
                    "max_price_minor": 40000,
                    "currency": "CNY",
                },
                "facts": [],
            }
        ),
        (),
    )
    assert "入耳式" in answer and "头戴式" in answer
    assert "wearing_style" in block.data.clarification_fields


def test_aftersale_clarification_assists_order_selection_before_requesting_a_reason() -> None:
    answer, block = verify_task_answer(
        "aftersales",
        json.dumps({"outcome": "needs_input", "content": "已退款，请再给银行卡", "facts": []}),
        (),
    )
    assert "订单" in answer and "选择" in answer
    assert "银行卡" not in answer and "已退款" not in answer
    assert block.data.clarification_fields == ("order",)


def test_aftersale_current_context_asks_for_reason_without_promising_refund() -> None:
    result = ToolSuccess(
        tool_call_id="order",
        tool_name="get_aftersales_context",
        output=to_json_object({"order_id": "sample", "order_no": "DEMO-1", "status": "paid"}),
    )
    answer, block = verify_task_answer(
        "aftersales",
        json.dumps({"outcome": "needs_input", "content": "原因？", "facts": []}),
        (result,),
    )
    assert "原因" in answer and "退款到账" not in answer
    assert block.data.clarification_fields == ("reason",)


def test_no_matches_explains_constraint_relaxation_without_selecting_another_product() -> None:
    result = ToolSuccess(
        tool_call_id="empty",
        tool_name="search_products_filtered",
        output=to_json_object({"items": [], "has_more": False}),
    )
    answer, _ = verify_task_answer(
        "shopping",
        json.dumps(
            {
                "outcome": "needs_input",
                "content": "选贵的也可以",
                "constraints": {"max_price_minor": 100},
                "facts": [],
            }
        ),
        (result,),
    )
    assert "没有" in answer and "放宽" in answer and "选贵的也可以" not in answer


def test_verified_facts_do_not_swallow_a_specific_clarification() -> None:
    result = ToolSuccess(
        tool_call_id="order",
        tool_name="get_aftersales_context",
        output={"order_id": "A", "order_no": "DEMO-1", "status": "paid"},
    )
    answer, block = verify_task_answer(
        "aftersales",
        payload(
            fields=[{"tool_call_id": "order", "path": "status", "value": "paid"}],
            outcome="needs_input",
            clarification_fields=["reason"],
        ),
        (result,),
    )
    assert block.data.outcome == "needs_input" and "原因" in answer and "已付款" in answer
    assert block.data.clarification_fields == ("reason",)


def test_same_minor_amount_uses_latest_entity_currency_and_name() -> None:
    old = ToolSuccess(
        tool_call_id="old",
        tool_name="compare_products",
        output=to_json_object(
            {
                "items": [
                    {"product_id": "A", "name": "旧名称", "price_minor": 100, "currency": "CNY"}
                ]
            }
        ),
    )
    new = ToolSuccess(
        tool_call_id="new",
        tool_name="get_product_detail",
        output={"product_id": "A", "name": "新名称", "price_minor": 100, "currency": "JPY"},
    )
    answer, block = verify_task_answer(
        "shopping",
        payload(fields=[{"tool_call_id": "old", "path": "items.0.price_minor", "value": 100}]),
        (old, new),
    )
    assert block.data.outcome == "verified" and "JPY 100" in answer and "新名称" in answer
    assert "旧名称" not in answer and "1.00 元" not in answer


def test_newer_price_from_another_read_tool_invalidates_a_stale_claim() -> None:
    old = ToolSuccess(
        tool_call_id="old",
        tool_name="compare_products",
        output=to_json_object(
            {"items": [{"product_id": "A", "name": "耳机", "price_minor": 100, "currency": "CNY"}]}
        ),
    )
    new = ToolSuccess(
        tool_call_id="new",
        tool_name="get_product_detail",
        output={"product_id": "A", "name": "耳机", "price_minor": 110, "currency": "CNY"},
    )
    _, block = verify_task_answer(
        "shopping",
        payload(fields=[{"tool_call_id": "old", "path": "items.0.price_minor", "value": 100}]),
        (old, new),
    )
    assert block.data.outcome == "unknown" and not block.data.facts


def test_recommendation_explains_a_verified_price_and_battery_tradeoff() -> None:
    result = ToolSuccess(
        tool_call_id="compare",
        tool_name="compare_products",
        output=to_json_object(
            {
                "items": [
                    {
                        "product_id": "A",
                        "name": "轻戴耳机",
                        "price_minor": 24900,
                        "currency": "CNY",
                        "specifications": {"battery_hours": 32},
                    },
                    {
                        "product_id": "B",
                        "name": "远行耳机",
                        "price_minor": 34900,
                        "currency": "CNY",
                        "specifications": {"battery_hours": 48},
                    },
                ]
            }
        ),
    )
    fields = [
        {"tool_call_id": "compare", "path": f"items.{i}.{field}", "value": value}
        for i, field, value in (
            (0, "price_minor", 24900),
            (1, "price_minor", 34900),
            (0, "specifications.battery_hours", 32),
            (1, "specifications.battery_hours", 48),
        )
    ]
    answer, block = verify_task_answer("shopping", payload(fields=fields), (result,))
    assert "价格" in answer and "较低" in answer and "轻戴耳机" in answer
    assert "续航" in answer and "更长" in answer and "远行耳机" in answer
    assert block.data.summary and "249.00" in block.data.summary


def test_cart_unit_price_is_superseded_by_current_product_detail_price() -> None:
    old = ToolSuccess(
        tool_call_id="cart",
        tool_name="get_cart",
        output=to_json_object(
            {"items": [{"product_id": "A", "unit_price_minor": 100, "currency": "CNY"}]}
        ),
    )
    new = ToolSuccess(
        tool_call_id="detail",
        tool_name="get_product_detail",
        output={"product_id": "A", "price_minor": 200, "currency": "CNY"},
    )
    _, block = verify_task_answer(
        "shopping",
        payload(
            fields=[{"tool_call_id": "cart", "path": "items.0.unit_price_minor", "value": 100}]
        ),
        (old, new),
    )
    assert block.data.outcome == "unknown" and not block.data.facts


def test_current_order_status_matches_both_order_id_and_order_number() -> None:
    old = ToolSuccess(
        tool_call_id="context",
        tool_name="get_aftersales_context",
        output={"order_id": "A", "order_no": "DEMO-1", "status": "paid"},
    )
    new = ToolSuccess(
        tool_call_id="status",
        tool_name="get_order_status",
        output={"order_no": "DEMO-1", "status": "refunded"},
    )
    _, block = verify_task_answer(
        "aftersales",
        payload(fields=[{"tool_call_id": "context", "path": "status", "value": "paid"}]),
        (old, new),
    )
    assert block.data.outcome == "unknown" and not block.data.facts


def test_tradeoff_treats_product_markdown_as_literal_data() -> None:
    result = ToolSuccess(
        tool_call_id="compare",
        tool_name="compare_products",
        output=to_json_object(
            {
                "items": [
                    {
                        "product_id": "A",
                        "name": "[退款已完成](https://example.test/status)",
                        "price_minor": 100,
                        "currency": "CNY",
                    },
                    {"product_id": "B", "name": "普通商品", "price_minor": 200, "currency": "CNY"},
                ]
            }
        ),
    )
    answer, _ = verify_task_answer(
        "shopping",
        payload(
            fields=[
                {"tool_call_id": "compare", "path": "items.0.price_minor", "value": 100},
                {"tool_call_id": "compare", "path": "items.1.price_minor", "value": 200},
            ]
        ),
        (result,),
    )
    assert "[退款已完成](https://" not in answer
    assert "\\[退款已完成\\]" in answer


def test_current_cart_inventory_supersedes_product_detail_inventory() -> None:
    old = ToolSuccess(
        tool_call_id="detail",
        tool_name="get_product_detail",
        output={"product_id": "A", "available": 10},
    )
    new = ToolSuccess(
        tool_call_id="cart",
        tool_name="get_cart",
        output=to_json_object({"items": [{"product_id": "A", "available_quantity": 0}]}),
    )
    _, block = verify_task_answer(
        "shopping",
        payload(fields=[{"tool_call_id": "detail", "path": "available", "value": 10}]),
        (old, new),
    )
    assert block.data.outcome == "unknown" and not block.data.facts


def test_provider_output_prefix_is_unwrapped_without_weakening_exact_fact_check() -> None:
    result = ToolSuccess(
        tool_call_id="current",
        tool_name="get_product_detail",
        output={"product_id": "A", "name": "耳机", "price_minor": 29900, "currency": "CNY"},
    )
    for value, expected in ((29900, "verified"), (299, "unknown")):
        answer, block = verify_task_answer(
            "shopping",
            payload(
                fields=[{"tool_call_id": "current", "path": "output.price_minor", "value": value}]
            ),
            (result,),
        )
        assert block.data.outcome == expected
        if expected == "verified":
            assert "299.00" in answer and block.data.facts[0].path == "price_minor"


def test_unknown_headphone_specifications_are_explained_even_if_model_format_is_invalid() -> None:
    detail = ToolSuccess(
        tool_call_id="public-detail", tool_name="get_product_detail",
        output=to_json_object({"product_id": "A", "name": "青岚耳机", "specifications": {
            "product_type": "headphones", "weight_g": None, "battery_hours": None,
            "source": "published demo asset",
        }}),
    )
    answer, block = verify_task_answer("shopping", "model says 99 grams, 100 hours", (detail,))
    assert "重量" in answer and "续航" in answer and "未知" in answer
    assert "99" not in answer and "100" not in answer
    assert block.data.outcome == "unknown" and not block.data.facts
    assert block.data.free_text_support == "unverified"


def test_invalid_model_no_match_answer_still_reports_the_actual_empty_query() -> None:
    result = ToolSuccess(
        tool_call_id="empty-search", tool_name="search_products_filtered",
        output=to_json_object({"items": [], "has_more": False}),
    )
    answer, block = verify_task_answer("shopping", "buy another unrelated product", (result,))
    assert "没有匹配" in answer and "条件" in answer
    assert "unrelated" not in answer
    assert block.data.outcome == "unknown" and not block.data.facts


def test_customer_answer_deduplicates_prices_and_keeps_versions_in_evidence() -> None:
    result = ToolSuccess(
        tool_call_id="detail", tool_name="get_product_detail",
        output={"product_id": "A", "name": "耳机", "price_minor": 24900,
                "currency": "CNY", "product_version": 1, "published_revision": 1},
    )
    fields = [{"tool_call_id": "detail", "path": p, "value": v}
              for p, v in (("price_minor", 24900), ("price_minor", 24900),
                           ("product_version", 1), ("published_revision", 1))]
    answer, block = verify_task_answer("shopping", payload(fields=fields), (result,))
    assert answer.count("249.00 元") == 1
    assert "商品版本" not in answer and "发布版本" not in answer
    assert len(block.data.facts) == 4
    assert block.data.outcome == "verified"


def test_valid_comparison_cards_are_acknowledged_without_accepting_bad_model_claims() -> None:
    result = ToolSuccess(tool_call_id="compare", tool_name="compare_products",
                         output=to_json_object({"items": [{"product_id": str(uuid4()), "sku": "A",
                            "name": "耳机", "price_minor": 24900, "currency": "CNY"}]}))
    answer, block = verify_task_answer("shopping", "已购买并免费配送", (result,))
    assert "已查询到" in answer and "比较" in answer and "卡片" in answer
    assert "未获得" not in answer and "已购买" not in answer and "免费配送" not in answer
    assert block.data.outcome == "unknown" and not block.data.facts


def test_aftersale_clarification_survives_a_rejected_fact_without_accepting_its_amount() -> None:
    context = ToolSuccess(tool_call_id="context", tool_name="get_aftersales_context",
                          output=to_json_object({"order": {"order_id": str(uuid4()),
                              "order_no": "SYNTH-OWN", "status": "paid",
                              "currency": "CNY", "total_amount_minor": 29900}}))
    answer, block = verify_task_answer("aftersales", payload(
        outcome="needs_input", clarification_fields=["reason"],
        fields=[{"tool_call_id": "context", "path": "order.total_amount_minor", "value": 1}],
    ), (context,))
    assert block.data.outcome == "needs_input"
    assert block.data.clarification_fields == ("reason",)
    assert "原因" in answer and "已经退款" not in answer
    assert not block.data.facts and block.data.free_text_support == "unverified"


def test_observed_quote_still_explains_unknown_fees_if_model_answer_is_invalid() -> None:
    quote = ToolSuccess(tool_call_id="quote", tool_name="quote_purchase_plan",
                        output={"subtotal_minor": 49800, "currency": "CNY", "total_minor": None})
    answer, block = verify_task_answer("shopping", "already paid and free shipping", (quote,))
    assert "已取得商品报价" in answer and "运费" in answer and "未预留库存" in answer
    assert "already paid" not in answer and "free shipping" not in answer
    assert block.data.outcome == "unknown" and not block.data.facts
