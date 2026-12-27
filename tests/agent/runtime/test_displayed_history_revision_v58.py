"""Controlled recorded-history continuation; no live provider or business service."""
# ruff: noqa: RUF001
import json
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import _saved_subjects, previous_outcome
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_historical_explanation_v58 import (
    SNAPSHOTS,
    T4,
    T5,
    current_references,
    derived_answer,
    explain,
)
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import TOOL_CONTEXT, options, runtime

MESSAGE = '刚才解释的这份清单，只替换第2款，其余保持原样。'
METADATA: dict[str, Any] = {
    'decision_version': 2, 'intent': 'revise_recommendation', 'updates': {}, 'evidence': {},
    'evidence_source': 'current_user_message', 'revision_mode': 'replace_one',
    'revision_reference': 'current_display',
    'revision_target': {'position': 2, 'quote': '只替换第2款'},
}


def revision_state(refs: SessionReferences, *, history: tuple[Presentation, ...] = (
    tuple(reversed(SNAPSHOTS))), reference: str = 'current_display',
) -> AgentRunState:
    state = AgentRunState(run_id=UUID(int=580001), user_message=MESSAGE, references=refs,
        task_mode='shopping', shopping_v2=True, previous_recommendation=SNAPSHOTS[4],
        recommendation_history=history)
    state.dialogue = DialogueDecision(MESSAGE, 'shopping', refs, shopping_v2=True,
                                      decision_version=2)
    state.dialogue.activate_semantic_authority()
    state.dialogue.accept_answer_metadata({'dialogue': {
        **METADATA, 'revision_reference': reference}})
    return state


@pytest.mark.asyncio
async def test_explanation_projection_then_pure_current_display_plan_binds_t4() -> None:
    explained, _ = await explain(derived_answer())
    refs = SessionReferences.model_validate_json(project_references(
        current_references(), explained.presentation).model_dump_json())
    state = revision_state(refs)
    plan = state.revision_plan()
    assert plan is not None and plan.source_valid and plan.target_index == 1
    assert plan.original_ids == tuple(r.product_id for r in T4.recommendations)
    state.validate_revision_source()
    assert state.previous_recommendation == SNAPSHOTS[4]


@pytest.mark.asyncio
async def test_complete_runtime_explain_then_replace_displayed_second_keeps_current_policy(
) -> None:
    explained, _ = await explain(derived_answer())
    refs = SessionReferences.model_validate_json(project_references(
        current_references(), explained.presentation).model_dump_json())
    subjects = _saved_subjects(T5, SNAPSHOTS[4])
    rows = [{**s, 'product_id': str(c.product_id), 'sku': f'CONTROLLED-{i}'}
            for i, (s, c) in enumerate(zip(subjects, T5.recommendations, strict=True))]
    # The new alternative costs149, which proves the old130 cap is not restored.
    assert rows[3]['price_minor'] == 14900
    tool = StubTool('search_products_filtered', output=json.loads(json.dumps({
        'items': rows, 'has_more': False})))
    call_id = 'controlled-v58-display-replacement'
    answer = {'outcome': 'answer', 'content': '按要求保留第一款，只替换第二款。',
        'facts': [], 'recommendations': [{
            'product_id': rows[i]['product_id'],
            'reason': '公开介绍：' + str(rows[i]['description']),
            'fact_refs': [{'tool_call_id': call_id, 'path': f'items.{i}.description'}],
        } for i in (0, 3)], 'next_question': None}
    wire = ModelAnswer(content=json.dumps(answer, ensure_ascii=False))
    provider = _SequenceProvider(ModelToolCall(request=ToolCallRequest(tool_call_id=call_id,
        name='search_products_filtered', arguments=to_json_object({
            'query': '', 'dialogue': METADATA}))), wire, wire)
    agent = runtime(provider, tool, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=UUID(int=580002), user_message=MESSAGE, task_mode='shopping',
        tool_context=TOOL_CONTEXT, references=refs, previous_recommendation=SNAPSHOTS[4],
        recommendation_history=tuple(reversed(SNAPSHOTS)))
    assert isinstance(result, AgentRunSuccess), result
    task = previous_outcome(result.presentation)
    assert task is not None and task.outcome == 'verified' and not task.issues, task
    assert len(provider.requests) == 2 and len(tool.calls) == 1
    assert tuple(r.product_id for r in task.recommendations) == (
        T4.recommendations[0].product_id, T5.recommendations[3].product_id)
    assert task.recommendation_source_run_id == UUID(int=580002)
    operation = task.verified_operation()
    assert operation is not None
    assert operation.before_product_ids == tuple(r.product_id for r in T4.recommendations)
    assert 'max_price_minor' not in task.constraints
    assert task.constraints.get('exclude_terms') in ([], ())
    assert task.recommendation_count_mode == 'unlimited'
    assert task.requested_recommendation_count is None
    assert 'max_price_minor' not in str(tool.calls)
    projected = project_references(refs, result.presentation)
    assert projected.recommendation_source_run_id == UUID(int=580002)
    assert projected.recommendation_count_mode == 'unlimited'
    assert projected.displayed_recommendation_source_run_id is None


@pytest.mark.asyncio
async def test_checked_historical_display_source_cannot_switch_during_revision() -> None:
    explained, _ = await explain(derived_answer())
    refs = project_references(current_references(), explained.presentation)
    state = revision_state(refs)
    state.validate_revision_source()
    assert state.dialogue is not None
    with pytest.raises(ValueError, match='source'), state.dialogue.metadata_transaction():
        state.dialogue.accept_answer_metadata({'dialogue': {
            **METADATA, 'revision_reference': 'saved_recommendation'}})
        state.validate_revision_source()
    assert state.dialogue.revision_reference == 'current_display'
    retained_plan = state.revision_plan()
    assert retained_plan is not None
    assert retained_plan.original_ids == tuple(r.product_id for r in T4.recommendations)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['missing', 'foreign', 'truncated', 'mismatch'])
async def test_display_source_must_be_complete_loaded_and_exact(kind: str) -> None:
    explained, _ = await explain(derived_answer())
    refs = project_references(current_references(), explained.presentation)
    history = tuple(reversed(SNAPSHOTS))
    if kind == 'missing':
        refs = refs.model_copy(update={'displayed_recommendation_source_run_id': None})
    elif kind == 'foreign':
        refs = refs.model_copy(update={'displayed_recommendation_source_run_id': UUID(int=99999)})
    elif kind == 'truncated':
        history = tuple(p.model_copy(update={'truncated': True}) for p in history)
    else:
        refs = refs.model_copy(update={'candidate_product_ids': tuple(
            reversed(refs.candidate_product_ids))})
    state = revision_state(refs, history=history)
    plan = state.revision_plan()
    assert plan is not None and not plan.source_valid
    with pytest.raises(ValueError, match='source'):
        state.validate_revision_source()
    assert state.previous_recommendation == SNAPSHOTS[4]


@pytest.mark.asyncio
async def test_explicit_latest_source_stays_t5_and_new_refs_read_with_flag_false() -> None:
    explained, _ = await explain(derived_answer())
    refs = SessionReferences.model_validate_json(project_references(
        current_references(), explained.presentation).model_dump_json())
    assert refs.displayed_recommendation_source_run_id == T4.recommendation_source_run_id
    assert 'displayed_recommendation_source_run_id' not in current_references().model_dump()
    state = revision_state(refs, reference='saved_recommendation')
    plan = state.revision_plan()
    assert plan is not None and plan.source_valid
    assert plan.original_ids == tuple(r.product_id for r in T5.recommendations)
    provider = _SequenceProvider(ModelAnswer(content='收到。'))
    agent = runtime(provider, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=False))
    result = await agent.run(run_id=UUID(int=580003), user_message='谢谢。',
        tool_context=TOOL_CONTEXT, references=refs, previous_recommendation=SNAPSHOTS[4],
        recommendation_history=tuple(reversed(SNAPSHOTS)))
    assert isinstance(result, AgentRunSuccess)
    final_refs = SessionReferences.model_validate_json(project_references(
        refs, result.presentation).model_dump_json())
    assert final_refs.displayed_recommendation_source_run_id == T4.recommendation_source_run_id
    assert final_refs.recommendation_source_run_id == T5.recommendation_source_run_id
    assert final_refs.recommendation_count_mode == 'unlimited'


@pytest.mark.asyncio
@pytest.mark.parametrize('intent', ['product_detail', 'compare'])
async def test_displayed_ordinals_for_read_tools_do_not_resolve_t5_second(intent: str) -> None:
    explained, _ = await explain(derived_answer())
    refs = project_references(current_references(), explained.presentation)
    message = ('看刚才清单第2款的详情。' if intent == 'product_detail'
               else '比较刚才清单第2款和第1款。')
    metadata = {**METADATA, 'intent': intent, 'revision_mode': None,
                'revision_reference': None, 'revision_target': None}
    arguments = ({'product_id': str(T5.recommendations[1].product_id)}
                 if intent == 'product_detail' else {
                     'product_ids': [str(T5.recommendations[1].product_id),
                                     str(T5.recommendations[0].product_id)]})
    subjects = _saved_subjects(T5, SNAPSHOTS[4])
    rows = [{**subjects[i], 'product_id': str(T5.recommendations[i].product_id), 'sku': f'ITEM-{i}'}
            for i in (2, 0)]
    tool = StubTool('get_product_detail' if intent == 'product_detail' else 'compare_products',
                    output=json.loads(json.dumps(rows[0] if intent == 'product_detail'
                                                 else {'items': rows})))
    answer = ModelAnswer(content='{"outcome":"unknown","content":"以下是已查询的公开资料。",'
                                  '"facts":[],"next_question":null}')
    provider = _SequenceProvider(ModelToolCall(request=ToolCallRequest(
        tool_call_id='controlled-read', name=tool.definition.name,
        arguments=to_json_object({**arguments, 'dialogue': metadata}))), answer, answer)
    agent = runtime(provider, tool, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2))
    result = await agent.run(run_id=UUID(int=580004), user_message=message, task_mode='shopping',
        tool_context=TOOL_CONTEXT, references=refs, previous_recommendation=SNAPSHOTS[4],
        recommendation_history=tuple(reversed(SNAPSHOTS)))
    assert isinstance(result, AgentRunSuccess) and len(tool.calls) == 1
    actual = tool.calls[0][1]
    if intent == 'product_detail':
        assert actual['product_id'] == str(T4.recommendations[1].product_id)
    else:
        assert actual['product_ids'] == tuple(
            str(r.product_id) for r in reversed(T4.recommendations))
