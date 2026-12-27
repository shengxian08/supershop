# ruff: noqa: RUF001
"""Historical explanation scope is corrected without replacing its verified collection."""

import json
from dataclasses import replace
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, SystemMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation

SOURCE = UUID("00000000-0000-0000-0000-000000000902")
EXPLANATION = (
    "上次三款分别依据公开介绍：随行保温杯适合日常携带，"
    "香氛扩香器是简洁外形的家用扩香器，帆布收纳包用于收纳随身小物。"
)


def _previous() -> Presentation:
    content = json.dumps({
        "outcome": "answer", "content": "按公开用途给出三项参考。",
        "recommendations": [{
            "product_id": str(IDS[index]), "reason": reason,
            "fact_refs": [{"tool_call_id": "search", "path": f"items.{index}.description"}],
        } for index, reason in enumerate((
            "公开介绍适合日常携带。", "公开介绍是简洁外形的家用扩香器。",
            "公开介绍用于收纳随身小物。",
        ))],
    }, ensure_ascii=False)
    _, task = verify_shopping_answer(content, (observation(),), intent="recommend",
                                     constraints={}, run_id=SOURCE)
    assert task.data.outcome == "verified" and len(task.data.recommendations) == 3
    return Presentation(blocks=(task,))


def _answer(intent: str, scope: str | None) -> ModelAnswer:
    metadata: dict[str, object] = {"intent": intent, "updates": {}, "evidence": {}}
    if scope is not None:
        metadata["answer_scope"] = scope
    task = _previous().blocks[0]
    assert isinstance(task, TaskOutcomeBlock)
    return ModelAnswer(content=json.dumps({
        "intent": intent, "dialogue": metadata, "outcome": "answer", "content": EXPLANATION,
        "recommendations": [item.model_dump(mode='json') for item in task.data.recommendations]
        if intent == 'explain_recommendation' else [],
    }, ensure_ascii=False))


@pytest.mark.asyncio
@pytest.mark.parametrize("corrected_scope", ["recommendations", None])
async def test_bad_why_scope_gets_one_correction_then_retains_three_saved_items(
    corrected_scope: str | None,
) -> None:
    previous = _previous()
    before = previous.model_dump_json()
    provider = ScriptedModelProvider([
        _answer("explain_recommendation", "constraints"),
        _answer("explain_recommendation", corrected_scope),
    ])
    search = StubTool("search_products_filtered")
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message="为什么推荐这三款？",
                             task_mode="shopping", tool_context=TOOL_CONTEXT,
                             previous_recommendation=previous)
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert result.model_steps == len(provider.requests) == 2
    assert result.tool_calls == 0 and not search.calls
    correction = provider.requests[1].messages[0]
    assert isinstance(correction, SystemMessage)
    assert "answer_scope" in correction.content and "explain_recommendation" in correction.content
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    saved = previous.blocks[0]
    assert isinstance(saved, TaskOutcomeBlock)
    assert task.data.intent == "explain_recommendation" and task.data.outcome == "verified"
    assert tuple(r.product_id for r in task.data.recommendations) == IDS[:3]
    assert task.data.recommendations == saved.data.recommendations
    assert task.data.facts == saved.data.facts and task.data.recommendation_source_run_id == SOURCE
    assert all(item.reason in result.answer for item in saved.data.recommendations)
    positions = [result.answer.index(f'{i}. **') for i in (1, 2, 3)]
    assert positions == sorted(positions)
    assert all(b.kind != "product_search" for b in result.presentation.blocks)
    assert previous.model_dump_json() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("first_error", ["scope", "missing_metadata"])
async def test_second_invalid_scope_cannot_be_normalized_or_gain_a_second_correction(
    first_error: str,
) -> None:
    invalid_scope = _answer("explain_recommendation", "constraints")
    first = invalid_scope if first_error == "scope" else ModelAnswer(
        content='{"outcome":"unknown","content":"Missing semantic metadata"}',
    )
    provider = ScriptedModelProvider([first, invalid_scope])
    search = StubTool("search_products_filtered")
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message="为什么推荐这三款？",
                             task_mode="shopping", tool_context=TOOL_CONTEXT,
                             previous_recommendation=_previous())
    assert isinstance(result, AgentRunFailure) and result.error.code == "INVALID_MODEL_RESPONSE"
    assert result.model_steps == len(provider.requests) == 2
    assert result.tool_calls == 0 and not search.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ["recommend", "revise_recommendation"])
async def test_legal_requirement_scope_keeps_intent_and_explains_unknown_without_query(
    intent: str,
) -> None:
    provider = ScriptedModelProvider([_answer(intent, "constraints")])
    search = StubTool("search_products_filtered")
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message="哪些要求尚无核验资料？",
                             task_mode="shopping", tool_context=TOOL_CONTEXT,
                             references=SessionReferences(selected_task="shopping",
                                 selected_constraints={"required_features": ("认证编号",)}))
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert result.model_steps == 1 and result.tool_calls == 0 and not search.calls
    task = next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.data.intent == intent and task.data.outcome == "unknown"
    assert task.data.constraints == {"required_features": ["认证编号"]}
    assert not task.data.recommendations and not task.data.facts
    assert "认证编号" in result.answer and "未核实" in result.answer
    assert "上次三款" not in result.answer
