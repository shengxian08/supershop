# ruff: noqa: RUF001
import json

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation


@pytest.mark.parametrize("summary,indices,preserve", [
    ("补齐三款，价位从低到高。", (3, 0, 1), False),
    ("补齐三款，价格从低到高。", (0, 2, 1), True),
    ("补齐三款，按售价降序。", (3, 1, 0), True),
    ("补齐三款，按售价降序。", (0, 3, 1), False),
    ("这三款不是按价格从低到高排列。", (3, 0, 1), True),
    ("这三款不是按价格从低到高排列。", (0, 2, 1), False),
    ("这三款不是没有按价格从低到高排列。", (3, 0, 1), False),
])
def test_summary_order_claim_must_match_actual_order_without_replacing_valid_choices(
    summary: str, indices: tuple[int, ...], preserve: bool,
) -> None:
    observed = observation()
    products = json.loads(observed.model_dump_json())["output"]["items"]
    answer = json.dumps({
        "intent": "recommend", "outcome": "answer", "content": summary,
        "recommendations": [
            {"product_id": str(IDS[i]), "reason": f"公开名称为{products[i]['name']}。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.name"}]}
            for i in indices
        ],
    }, ensure_ascii=False)
    text, outcome = verify_shopping_answer(
        answer, (observed,), intent="recommend", constraints={}, requested_count=3,
    )
    assert outcome.data.outcome == "verified"
    assert tuple(r.product_id for r in outcome.data.recommendations) == tuple(
        IDS[i] for i in indices
    )
    assert (summary in text) is preserve
    assert bool(outcome.data.issues) is not preserve


def test_one_product_reason_cannot_certify_the_whole_list_order() -> None:
    from tests.agent.runtime.test_shopping_reason_claims_v14 import _verify

    _, data = _verify("这些选择价格从低到高。")
    assert data.outcome == "unknown" and not data.recommendations
