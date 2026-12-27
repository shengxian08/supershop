import json

from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_value


def observation() -> ToolSuccess:
    return ToolSuccess(
        tool_call_id="quote-1",
        tool_name="quote_purchase_plan",
        output={
            "subtotal_minor": 597,
            "total_minor": None,
            "currency": "CNY",
            "stock_sufficient": True,
            "observed_at": "2026-10-04T00:00:00Z",
        },
    )


def envelope(value: object, path: str = "subtotal_minor") -> str:
    return json.dumps(
        {
            "outcome": "answer",
            "content": "选购建议",
            "constraints": {"budget_minor": 600},
            "facts": [{"tool_call_id": "quote-1", "path": path, "value": value}],
        }
    )


def test_critical_fact_is_verified_only_against_exact_observation() -> None:
    answer, block = verify_task_answer("shopping", envelope(597), (observation(),))
    assert block.data.outcome == "verified" and block.data.facts[0].value == 597
    assert block.data.facts[0].observed_at == "2026-10-04T00:00:00Z"
    assert block.data.free_text_support == "unverified"
    assert "5.97" in answer
    for incorrect in (598, "597", True):
        _, failed = verify_task_answer("shopping", envelope(incorrect), (observation(),))
        assert failed.data.outcome == "unknown" and not failed.data.facts


def test_unknown_total_is_not_a_verified_quote_and_plain_text_cannot_claim_execution() -> None:
    _, block = verify_task_answer("shopping", envelope(None, "total_minor"), (observation(),))
    assert block.data.outcome == "unknown"
    answer, block = verify_task_answer("aftersales", "已退款到账", ())
    assert block.data.outcome == "unknown" and "已退款到账" not in answer


def test_saved_proposal_is_confirmation_required_even_when_model_claims_execution() -> None:
    proposal = ToolSuccess(
        tool_call_id="proposal-1",
        tool_name="prepare_aftersales_request",
        output={
            "id": "public-proposal",
            "status": "pending",
            "requires_explicit_confirmation": True,
        },
    )
    answer, block = verify_task_answer("aftersales", "已提交并退款", (proposal,))
    assert block.data.outcome == "needs_confirmation"
    assert "独立确认" in answer and "已提交" not in answer


def test_merchant_draft_is_retained_as_unverified_and_needs_current_fact_support() -> None:
    draft = "让工作更轻松:公开测试商品文案"
    payload = json.loads(envelope(597))
    payload["content"] = draft
    _, block = verify_task_answer("merchant_ops", json.dumps(payload), (observation(),))
    assert block.data.draft == draft and block.data.free_text_support == "unverified"
    payload["facts"][0]["value"] = 598
    _, invalid = verify_task_answer("merchant_ops", json.dumps(payload), (observation(),))
    assert invalid.data.draft is None and invalid.data.outcome == "unknown"


def test_pending_proposal_retains_verified_facts_and_unverified_merchant_draft() -> None:
    draft = "公开提案草稿: 等待商家核对"
    payload = json.loads(envelope(597))
    payload["content"] = draft
    proposal = ToolSuccess(
        tool_call_id="proposal-1",
        tool_name="propose_catalog_change",
        output={"status": "pending", "requires_explicit_confirmation": True},
    )
    answer, block = verify_task_answer(
        "merchant_ops", json.dumps(payload), (observation(), proposal)
    )
    assert block.data.outcome == "needs_confirmation" and "独立确认" in answer
    assert block.data.draft == draft and block.data.facts[0].value == 597


def _products(call_id: str, name: str, items: list[dict[str, str | int | None]]) -> ToolSuccess:
    return ToolSuccess(tool_call_id=call_id, tool_name=name, output=to_json_value({"items": items}))


def test_different_product_queries_do_not_supersede_each_other() -> None:
    a = _products("a", "search_products_filtered", [{"product_id": "A", "price_minor": 100}])
    b = _products("b", "search_products_filtered", [{"product_id": "B", "price_minor": 200}])
    payload = json.dumps(
        {
            "outcome": "answer",
            "content": "比较",
            "facts": [
                {"tool_call_id": "a", "path": "items.0.price_minor", "value": 100},
                {"tool_call_id": "b", "path": "items.0.price_minor", "value": 200},
            ],
        }
    )
    _, block = verify_task_answer("shopping", payload, (a, b))
    assert block.data.outcome == "verified" and len(block.data.facts) == 2


def test_reordered_products_keep_entity_identity_and_real_reprices_invalidate() -> None:
    first = _products(
        "quote-1",
        "compare_products",
        [{"product_id": "A", "price_minor": 100}, {"product_id": "B", "price_minor": 200}],
    )
    for latest_price, expected in [(100, "verified"), (110, "unknown"), (None, "unknown")]:
        later = _products(
            "later",
            "compare_products",
            [
                {"product_id": "B", "price_minor": 200},
                {"product_id": "A", "price_minor": latest_price},
            ],
        )
        _, block = verify_task_answer(
            "shopping", envelope(100, "items.0.price_minor"), (first, later)
        )
        assert block.data.outcome == expected
