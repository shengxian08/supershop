# ruff: noqa: RUF001
"""Quoted turn-local recommendation counts reach final runtime verification."""

import json
from dataclasses import replace

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, SystemMessage
from ecommerce_agent.agent.models.dialogue import requested_recommendation_count
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.presentation.models import ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS

MESSAGE = "清单总共两件，分别说明适用场景"
NAMES = ("候选甲", "候选乙", "候选丙")


def _answer(count: int) -> ModelAnswer:
    return ModelAnswer(content=json.dumps({
        "outcome": "answer", "content": "按公开介绍列出参考商品。",
        "recommendations": [
            {"product_id": str(IDS[index]), "reason": "公开介绍适合日常携带。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{index}.description"}]}
            for index in range(count)
        ],
    }, ensure_ascii=False))


@pytest.mark.asyncio
@pytest.mark.parametrize("corrected_count", [2, 3])
async def test_semantic_quantity_repairs_final_cards_without_filtering_or_persisting_count(
    corrected_count: int,
) -> None:
    # This wording deliberately has no count under the legacy intent-prefix
    # parser; the model's quoted, validated decision must drive verification.
    assert requested_recommendation_count(MESSAGE) is None
    search = StubTool("search_products_filtered", output={
        "items": tuple({
            "product_id": str(id_), "sku": f"SKU-{index}", "name": NAMES[index],
            "description": "适合日常携带。", "price_minor": 9900, "currency": "CNY",
            "available": 4,
        } for index, id_ in enumerate(IDS[:3])),
        "has_more": False,
    })
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest(
            tool_call_id="search", name=search.definition.name,
            arguments={"dialogue": {
                "intent": "recommend", "updates": {"requested_count": 2},
                "evidence": {"requested_count": "总共两件"},
            }},
        )),
        _answer(3),
        _answer(corrected_count),
    ])
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message=MESSAGE,
                             task_mode="shopping", tool_context=TOOL_CONTEXT)

    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert result.model_steps == 3 and result.tool_calls == len(search.calls) == 1
    assert len(provider.requests) == 3 and not provider.requests[-1].tools
    correction = provider.requests[-1].messages[0]
    assert isinstance(correction, SystemMessage) and "数量" in correction.content
    assert "requested_count" not in search.calls[0][1]
    assert "dialogue" not in search.calls[0][1]
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert "requested_count" not in task.data.constraints
    persisted = project_references(provider.requests[0].references, result.presentation)
    assert "requested_count" not in (persisted.selected_constraints or {})
    cards = tuple(p for b in result.presentation.blocks if isinstance(b, ProductSearchBlock)
                  for p in b.data.items)
    if corrected_count == 2:
        assert task.data.outcome == "verified"
        assert tuple(r.product_id for r in task.data.recommendations) == IDS[:2]
        assert tuple(p.product_id for p in cards) == IDS[:2]
        assert result.answer.index(NAMES[0]) < result.answer.index(NAMES[1])
        assert NAMES[2] not in result.answer
    else:
        assert task.data.outcome == "unknown" and not task.data.recommendations
        assert not cards
        # A failed selection may now show bounded, explicitly non-recommendation
        # facts. The rejected model's three-item list must never be published.
        assert "尚未形成新的推荐" in result.answer
        assert "按公开介绍列出参考商品" not in result.answer
        assert 0 < len(task.data.facts) <= 6
        factual_names = {fact.subject for fact in task.data.facts}
        assert all(name not in result.answer or name in factual_names for name in NAMES)
        assert all(fact.product_id in IDS for fact in task.data.facts)
        assert NAMES[2] not in result.answer
        assert any("数量" in issue for issue in task.data.issues)
