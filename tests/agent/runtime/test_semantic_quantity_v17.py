# ruff: noqa: RUF001
import json

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import Presentation
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation
from tests.agent.runtime.test_shopping_quality_recovery_v8 import _history


@pytest.mark.parametrize("selected,requested,valid", [
    (2, 2, True), (3, 2, False), (1, 2, False), (2, None, True),
])
def test_validated_semantic_quantity_controls_published_list(
    selected: int, requested: int | None, valid: bool,
) -> None:
    observed = observation()
    products = json.loads(observed.model_dump_json())["output"]["items"]
    answer = json.dumps({
        "intent": "recommend", "outcome": "answer", "content": "供你参考。",
        "recommendations": [
            {"product_id": str(IDS[i]), "reason": f"公开名称为{products[i]['name']}。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.name"}]}
            for i in range(selected)
        ],
    }, ensure_ascii=False)
    _, outcome = verify_shopping_answer(
        answer, (observed,), intent="recommend", constraints={},
        user_message="先照这个数量挑选" if requested else "不要固定推荐三件，数量不限",
        requested_count=requested,
    )
    assert (outcome.data.outcome == "verified") is valid
    assert len(outcome.data.recommendations) == (selected if valid else 0)


@pytest.mark.parametrize("message,indices,valid", [
    ("把第二款换掉，从清单里另选一件", (0, 3, 2), True),
    ("把第二款换掉，从清单里另选一件", (3,), False),
    ("把第一款换掉，再把整份清单缩到一件", (3,), True),
])
def test_local_replacement_contract_keeps_whole_list_despite_replacement_quantity(
    message: str, indices: tuple[int, ...], valid: bool,
) -> None:
    observed = observation()
    products = json.loads(observed.model_dump_json())["output"]["items"]
    answer = json.dumps({
        "intent": "revise_recommendation", "outcome": "answer", "content": "供你参考。",
        "recommendations": [
            {"product_id": str(IDS[i]), "reason": f"公开名称为{products[i]['name']}。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.name"}]}
            for i in indices
        ],
    }, ensure_ascii=False)
    _, outcome = verify_shopping_answer(
        answer, (observed,), intent="revise_recommendation", constraints={},
        user_message=message, requested_count=1, previous=Presentation(blocks=(_history(),)),
    )
    assert (outcome.data.outcome == "verified") is valid
    assert tuple(r.product_id for r in outcome.data.recommendations) == (
        tuple(IDS[i] for i in indices) if valid else ()
    )
