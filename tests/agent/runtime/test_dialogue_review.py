"""Independent review findings must fail before the grouped correction."""

# ruff: noqa: RUF001
import json
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.presentation.models import Presentation, ProductDetailBlock, ProductDetailData
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.sessions.task_routing import resolve_task_mode
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object

A = "d3000000-0000-4000-8000-000000000001"
B = "d3000000-0000-4000-8000-000000000002"


def product(id_: str = A, price: int = 10000, stock: int = 5) -> dict[str, object]:
    return {
        "product_id": id_,
        "name": "同名耳机",
        "sku": id_,
        "price_minor": price,
        "currency": "CNY",
        "available": stock,
    }


def result(items: list[dict[str, object]]) -> ToolSuccess:
    return ToolSuccess(
        tool_call_id="search",
        tool_name="search_products_filtered",
        output=to_json_object({"items": items, "has_more": False}),
    )


def envelope(**extra: object) -> str:
    return json.dumps(
        {"outcome": "answer", "content": "说明", "facts": [], **extra}, ensure_ascii=False
    )


def test_same_named_recommendation_uses_only_its_actual_product_id_facts() -> None:
    observed = result([product(), product(B, 90000, 50)])
    facts = [
        {"tool_call_id": "search", "path": f"items.{i}.price_minor", "value": price}
        for i, price in enumerate([10000, 90000])
    ]
    _, block = verify_task_answer(
        "shopping", envelope(facts=facts, recommended_product_id=A), (observed,), intent="recommend"
    )
    assert not any("900.00" in r for r in block.data.recommendation_reasons)


def test_explicit_recommendation_must_have_current_positive_stock() -> None:
    text, block = verify_task_answer(
        "shopping",
        envelope(recommended_product_id=A),
        (result([product(stock=0)]),),
        intent="recommend",
    )
    assert block.data.recommended_product_id is None and "先推荐" not in text


def test_latest_quote_prevents_resurrecting_old_search_price_or_stock() -> None:
    quote = ToolSuccess(
        tool_call_id="quote",
        tool_name="quote_purchase_plan",
        output=to_json_object(
            {
                "lines": [
                    {
                        "product": product(price=20000, stock=0),
                        "quantity": 1,
                        "subtotal_minor": 20000,
                    }
                ],
                "currency": "CNY",
                "subtotal_minor": 20000,
                "stock_sufficient": False,
            }
        ),
    )
    text, block = verify_task_answer(
        "shopping",
        envelope(recommended_product_id=A),
        (result([product()]), quote),
        intent="recommend",
    )
    assert "100.00" not in text and block.data.recommended_product_id is None
    assert any(f.value == 20000 for f in block.data.facts)


def test_cancel_budget_cannot_remove_the_still_required_wearing_style() -> None:
    decision = DialogueDecision(
        "取消预算，仍然要入耳耳机",
        "shopping",
        SessionReferences(selected_constraints={"wearing_style": "in_ear"}),
    )
    with pytest.raises(ValueError):
        decision.prepare(
            ToolCallRequest(
                tool_call_id="query",
                name="search_products_filtered",
                arguments={
                    "dialogue": {
                        "updates": {"wearing_style": None},
                        "evidence": {"wearing_style": "取消预算"},
                    }
                },
            )
        )
    assert decision.constraints["wearing_style"] == "in_ear"


def test_one_different_detail_does_not_erase_explicit_selection() -> None:
    detail = ProductDetailBlock(
        data=ProductDetailData.model_validate({**product(B), "description": "公开说明"})
    )
    task = TaskOutcomeBlock(
        data=TaskOutcome(task_mode="shopping", outcome="unknown", intent="product_detail")
    )
    references = project_references(
        SessionReferences(product_ids=(UUID(A),), selected_product_id=UUID(A)),
        Presentation(blocks=(detail, task)),
    )
    assert references.selected_product_id == UUID(A)


def test_pending_use_case_question_is_routed_and_remembered() -> None:
    assert resolve_task_mode("办公", "shopping") == "shopping"
    decision = DialogueDecision(
        "办公",
        "shopping",
        SessionReferences(
            selected_task="shopping",
            pending_question="use_case",
            selected_constraints={"product_type": "keyboard"},
        ),
    )
    assert decision.constraints["use_case"] == "office"


def test_pending_budget_question_accepts_bare_money_without_losing_other_conditions() -> None:
    decision = DialogueDecision(
        "300元",
        "shopping",
        SessionReferences(
            selected_task="shopping",
            pending_question="budget",
            selected_constraints={
                "product_type": "headphones",
                "wearing_style": "in_ear",
                "max_price_minor": 50000,
                "currency": "CNY",
            },
        ),
    )
    assert (
        decision.constraints["max_price_minor"] == 30000
        and decision.constraints["wearing_style"] == "in_ear"
    )


@pytest.mark.parametrize("message", ["查看订单 ORDER-1 的退款申请进度", "不要申请售后，只查询物流"])
def test_readonly_application_status_and_negation_do_not_enable_preparation(message: str) -> None:
    assert DialogueDecision(message, "aftersales", SessionReferences()).intent in {
        "order_lookup",
        "tracking",
    }


def test_negated_noise_cancelling_is_not_a_positive_requirement() -> None:
    decision = DialogueDecision("不要降噪的耳机", "shopping", SessionReferences())
    assert decision.constraints["noise_cancelling"] is False


def test_explicit_restart_remains_in_shopping_and_clears_a_previous_selection() -> None:
    assert resolve_task_mode("重新开始", "shopping") == "shopping"
    task = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping", outcome="unknown", intent="browse_catalog", constraints={}
        )
    )
    previous = SessionReferences(
        product_ids=(UUID(A),),
        selected_product_id=UUID(A),
        selected_constraints={"wearing_style": "in_ear"},
    )
    updated = project_references(previous, Presentation(blocks=(task,)))
    assert updated.selected_product_id is None and not updated.selected_constraints


def test_an_explicit_hard_use_case_replaces_a_previous_soft_preference() -> None:
    decision = DialogueDecision(
        "必须适合办公",
        "shopping",
        SessionReferences(
            selected_constraints={"use_case": "office"}, preference_fields=("use_case",)
        ),
    )
    assert "use_case" not in decision.preference_fields


def test_explicit_replacement_category_wins_over_rejected_category() -> None:
    decision = DialogueDecision("不要耳机，换成键盘", "shopping", SessionReferences())
    assert decision.constraints["product_type"] == "keyboard"
