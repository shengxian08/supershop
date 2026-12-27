"""Actual executed history, with explicitly derived source-bound corrections."""
# ruff: noqa: RUF001
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import AssistantMessage, ModelAnswer, UserMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcome
from ecommerce_agent.sessions.reference_projection import project_references
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_runtime import TOOL_CONTEXT, options, runtime

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v58_actual_historical_explanation.json')
                    .read_text(encoding='utf-8'))
SNAPSHOTS = tuple(Presentation.model_validate(c['presentation']) for c in FIXTURE['cases'][:6])
def task_of(snapshot: Presentation) -> TaskOutcome:
    result = previous_outcome(snapshot)
    assert result is not None
    return result


T4 = task_of(SNAPSHOTS[3])
T5 = task_of(SNAPSHOTS[4])


def derived_answer(*, source: str | None = None, correct_refs: bool = True) -> str:
    """Controlled answer, never attributed to the original provider."""
    wire = json.loads(FIXTURE['original_public'][0])
    wire['content'] = '以下按那份清单原顺序解释当时的选择；当时保留每件130元上限。'
    for item, saved in zip(wire['recommendations'], T4.recommendations, strict=True):
        item['reason'] = saved.reason
    wire['dialogue']['explanation_source_run_id'] = source or str(T4.recommendation_source_run_id)
    if correct_refs:
        for item, saved in zip(wire['recommendations'], T4.recommendations, strict=True):
            item['fact_refs'] = [r.model_dump(mode='json') for r in saved.fact_refs]
    return json.dumps(wire, ensure_ascii=False)


def current_references() -> SessionReferences:
    refs = SessionReferences()
    for saved in SNAPSHOTS:
        refs = project_references(refs, saved)
    return refs


async def explain(*answers: str, history: tuple[Presentation, ...] = tuple(reversed(SNAPSHOTS)),
                  latest: Presentation = SNAPSHOTS[4], message: str | None = None,
                  **kwargs: Any) -> tuple[AgentRunSuccess, _SequenceProvider]:
    provider = _SequenceProvider(*(ModelAnswer(content=c) for c in answers))
    agent = runtime(provider, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=UUID(FIXTURE['cases'][6]['run_id']),
        user_message=message or FIXTURE['cases'][6]['message'], task_mode='shopping',
        tool_context=TOOL_CONTEXT, previous_recommendation=latest,
        recommendation_history=history, references=current_references(),
        history=tuple(m for c in FIXTURE['cases'][:6] for m in (
            UserMessage(content=c['message']), AssistantMessage(content=c['answer']))), **kwargs)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None and result.tool_calls == 0
    return result, provider


@pytest.mark.asyncio
async def test_actual_history_is_exposed_and_selected_before_real_metadata_verification() -> None:
    result, provider = await explain(derived_answer())
    task = previous_outcome(result.presentation)
    assert task is not None and task.outcome == 'verified' and not task.issues
    assert task.recommendation_source_run_id == T4.recommendation_source_run_id
    assert tuple(r.product_id for r in task.recommendations) == tuple(
        r.product_id for r in T4.recommendations)
    assert task.facts == T4.facts
    assert len(provider.requests) == 1
    prompt = str(provider.requests[0])
    assert str(T4.recommendation_source_run_id) in prompt
    assert T4.recommendations[0].fact_refs[0].tool_call_id in prompt
    assert 'max_price_minor' not in task.constraints
    assert task.constraints.get('exclude_terms') in ([], ())
    assert task.recommendation_count_mode == 'unlimited'
    assert task.requested_recommendation_count is None
    refs = project_references(current_references(), result.presentation)
    assert refs.recommendation_source_run_id == T5.recommendation_source_run_id
    assert refs.recommendation_count_mode == 'unlimited'
    assert 'max_price_minor' not in (refs.selected_constraints or {})


@pytest.mark.asyncio
async def test_original_bad_public_pair_never_expands_historical_two_to_latest_four() -> None:
    result, provider = await explain(*FIXTURE['original_public'])
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and task.outcome == 'unknown'
    assert not task.recommendations and task.recommendation_source_run_id is None


@pytest.mark.asyncio
async def test_one_correction_can_declare_derived_t4_source_and_refs() -> None:
    result, provider = await explain(FIXTURE['original_public'][0], derived_answer())
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and not task.issues
    assert task.recommendation_source_run_id == T4.recommendation_source_run_id
    assert len(task.recommendations) == 2


@pytest.mark.asyncio
async def test_bad_refs_replay_only_explicit_source_and_keep_current_policy() -> None:
    bad = derived_answer(correct_refs=False)
    result, provider = await explain(bad, bad)
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and task.answer_origin == 'fallback' and task.issues
    assert task.recommendation_source_run_id == T4.recommendation_source_run_id
    assert task.recommendations == T4.recommendations and task.facts == T4.facts
    assert 'max_price_minor' not in task.constraints
    assert task.recommendation_count_mode == 'unlimited'
    assert task.requested_recommendation_count is None


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['unknown', 'malformed', 'truncated', 'missing_facts', 'compare',
                                 'oversized'])
async def test_unavailable_source_clarifies_atomically(kind: str) -> None:
    saved = SNAPSHOTS[3]
    source = str(T4.recommendation_source_run_id)
    if kind == 'unknown':
        source = 'd5800000-0000-4000-8000-000000000999'
    elif kind == 'malformed':
        source = 'not-a-source-uuid'
    elif kind == 'truncated':
        saved = saved.model_copy(update={'truncated': True})
    else:
        update: dict[str, Any] = {'facts': ()} if kind == 'missing_facts' else (
            {'intent': 'compare'} if kind == 'compare' else
            {'recommendations': tuple(r.model_copy(update={'reason': '界' * 1200})
                                      for r in T4.recommendations),
             'facts': tuple(f.model_copy(update={'display_value': '界' * 1200})
                            for f in T4.facts)})
        saved = saved.model_copy(update={'blocks': tuple(
            b.model_copy(update={'data': b.data.model_copy(update=update)})
            if b.kind == 'agent_task' else b for b in saved.blocks)})
    wire = derived_answer(source=source)
    result, provider = await explain(wire, wire, history=(saved,))
    task = previous_outcome(result.presentation)
    assert len(provider.requests) <= 2
    assert task is not None and task.outcome == 'unknown' and not task.recommendations
    assert task.recommendation_source_run_id is None
    assert 'max_price_minor' not in task.constraints


def test_history_projection_is_atomic_bounded_and_source_deduplicated() -> None:
    from ecommerce_agent.agent.runtime.recommendation_history import (
        bounded_recommendation_history,
        history_context,
    )
    # Same IDs deliberately occur in different sources; identity overlap is no selector.
    copies = tuple(SNAPSHOTS[3].model_copy(update={'blocks': tuple(
        b.model_copy(update={'data': b.data.model_copy(update={
            'recommendation_source_run_id': UUID(int=100 + i)})})
        if b.kind == 'agent_task' else b for b in SNAPSHOTS[3].blocks)}) for i in range(12))
    bounded = bounded_recommendation_history((*copies, copies[0]), SNAPSHOTS[4])
    assert 1 <= len(bounded) <= 8
    assert len({task_of(p).recommendation_source_run_id for p in bounded}) == len(bounded)
    context = history_context(bounded)
    assert len(context.encode('utf-8')) <= 16384
    assert all(str(task_of(p).recommendation_source_run_id) in context for p in bounded)


@pytest.mark.asyncio
async def test_checked_source_cannot_switch_to_latest_during_correction() -> None:
    first = derived_answer(correct_refs=False)
    switched = derived_answer(source=str(T5.recommendation_source_run_id), correct_refs=False)
    result, provider = await explain(first, switched)
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and task.outcome == 'unknown' and not task.recommendations


@pytest.mark.asyncio
async def test_source_is_retained_when_repair_omits_optional_selector() -> None:
    second = json.loads(derived_answer())
    second['dialogue'].pop('explanation_source_run_id')
    result, provider = await explain(derived_answer(correct_refs=False),
                                     json.dumps(second, ensure_ascii=False))
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and task.recommendation_source_run_id == T4.recommendation_source_run_id
    assert not task.issues


@pytest.mark.asyncio
async def test_unresolved_original_target_cannot_expand_on_malformed_repair() -> None:
    result, provider = await explain(FIXTURE['original_public'][0], '{}')
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and task.outcome == 'unknown' and not task.recommendations


@pytest.mark.asyncio
@pytest.mark.parametrize('wrong_price', [False, True])
async def test_same_product_and_identical_reference_paths_remain_source_bound(
    wrong_price: bool,
) -> None:
    # Derived old source says 88; latest says 99 for the same ID and same call/path.
    old_task = T4.model_copy(update={'facts': tuple(
        f.model_copy(update={'value': 8800, 'display_value': '88.00 元'})
        if f.product_id == T4.recommendations[0].product_id and f.path.endswith('price_minor')
        else f for f in T4.facts)})
    old = SNAPSHOTS[3].model_copy(update={'blocks': tuple(
        b.model_copy(update={'data': old_task}) if b.kind == 'agent_task' else
        b.model_copy(update={'data': b.data.model_copy(update={'items': tuple(
            p.model_copy(update={'price_minor': 8800}) if p.product_id
            == T4.recommendations[0].product_id else p for p in b.data.items)})})
        if isinstance(b, ProductSearchBlock) else b
        for b in SNAPSHOTS[3].blocks)})
    latest = SNAPSHOTS[3].model_copy(update={'blocks': tuple(
        b.model_copy(update={'data': T4.model_copy(update={
            'recommendation_source_run_id': T5.recommendation_source_run_id})})
        if b.kind == 'agent_task' else b for b in SNAPSHOTS[3].blocks)})
    wire = json.loads(derived_answer())
    wire['recommendations'][0]['reason'] = (
        '公开介绍为适合日常携带的保温杯；当时价格' + ('99.00' if wrong_price else '88.00') + '元。')
    content = json.dumps(wire, ensure_ascii=False)
    result, provider = await explain(content, content, history=(old,), latest=latest)
    task = previous_outcome(result.presentation)
    assert task is not None and task.recommendation_source_run_id == T4.recommendation_source_run_id
    assert task.facts == old_task.facts
    assert len(provider.requests) == (2 if wrong_price else 1)
    assert task.answer_origin == ('fallback' if wrong_price else 'grounded')


@pytest.mark.asyncio
async def test_default_why_uses_latest_and_history_does_not_restore_current_policy() -> None:
    wire = json.loads(FIXTURE['original_public'][0])
    wire['content'] = '以下按最新推荐清单的原顺序说明理由。'
    wire['recommendations'] = [r.model_dump(mode='json') for r in T5.recommendations]
    content = json.dumps(wire, ensure_ascii=False)
    result, provider = await explain(content, content, message='为什么选刚才这份清单？')
    task = previous_outcome(result.presentation)
    assert task is not None and task.recommendation_source_run_id == T5.recommendation_source_run_id
    assert len(provider.requests) == 1 and not task.issues
    assert task.recommendation_count_mode == 'unlimited'
    assert len(task.recommendations) == 4


@pytest.mark.asyncio
async def test_next_turn_retains_latest_source_and_unlimited_current_policy() -> None:
    result, _ = await explain(derived_answer())
    refs = project_references(current_references(), result.presentation)
    assert refs.candidate_product_ids == tuple(r.product_id for r in T4.recommendations)
    from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
    from ecommerce_agent.agent.runtime.state import AgentRunState
    state = AgentRunState(run_id=UUID(int=5858), user_message='继续推荐。', references=refs,
                          task_mode='shopping', previous_recommendation=SNAPSHOTS[4],
                          recommendation_history=tuple(reversed(SNAPSHOTS)), shopping_v2=True)
    state.dialogue = DialogueDecision('继续推荐。', 'shopping', refs,
                                      shopping_v2=True, decision_version=2)
    state.dialogue.activate_semantic_authority()
    state.dialogue.accept_answer_metadata({'dialogue': {
        'decision_version': 2, 'intent': 'recommend', 'updates': {}, 'evidence': {},
        'revision_mode': None, 'revision_reference': None, 'revision_target': None}})
    assert state.explanation_recommendation() == SNAPSHOTS[4]
    assert not state._current_revision_source_matches()
    assert state.dialogue.count_mode == 'unlimited' and state.dialogue.requested_count is None
    assert 'max_price_minor' not in state.dialogue.constraints


def test_history_rejects_twenty_one_products_and_conflicting_duplicate_source() -> None:
    from ecommerce_agent.agent.runtime.recommendation_history import bounded_recommendation_history
    excessive = SNAPSHOTS[3].model_copy(update={'blocks': tuple(
        b.model_copy(update={'data': T4.model_copy(update={
            'recommendations': (T4.recommendations[0],) * 21})})
        if b.kind == 'agent_task' else b for b in SNAPSHOTS[3].blocks)})
    assert not bounded_recommendation_history((excessive,))
    assert not bounded_recommendation_history((SNAPSHOTS[3], excessive))


def test_small_complete_sources_reach_the_eight_snapshot_limit_including_latest() -> None:
    from ecommerce_agent.agent.runtime.recommendation_history import bounded_recommendation_history
    from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
    choice = T4.recommendations[0]
    fact = next(f for f in T4.facts if f.product_id == choice.product_id
                and f.path.endswith('description'))
    reference = next(r for r in choice.fact_refs if r.path == fact.path)
    copies = tuple(Presentation(blocks=(TaskOutcomeBlock(data=T4.model_copy(update={
        'recommendations': (choice.model_copy(update={'fact_refs': (reference,)}),),
        'facts': (fact,), 'recommendation_source_run_id': UUID(int=100 + i),
    })),)) for i in range(12))
    assert len(bounded_recommendation_history(copies)) == 8
    assert len(bounded_recommendation_history(copies, SNAPSHOTS[4])) == 7


@pytest.mark.asyncio
async def test_flag_false_keeps_legacy_answer_and_omits_extra_history_context() -> None:
    results = []
    for history in ((), tuple(reversed(SNAPSHOTS))):
        provider = _SequenceProvider(ModelAnswer(content='收到。'))
        agent = runtime(provider, runtime_options=replace(options(),
            shopping_dialogue_v2_enabled=False))
        result = await agent.run(run_id=UUID(int=5859), user_message='谢谢。',
            task_mode='shopping', tool_context=TOOL_CONTEXT, references=current_references(),
            previous_recommendation=SNAPSHOTS[4], recommendation_history=history)
        assert isinstance(result, AgentRunSuccess)
        assert 'RECOMMENDATION_HISTORY_DATA' not in str(provider.requests[0])
        results.append((result.answer, result.presentation))
    assert results[0] == results[1]


def test_selector_is_in_emitted_semantic_schema_and_invalid_intent_rolls_back() -> None:
    from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
    decision = DialogueDecision('继续推荐。', 'shopping', current_references(),
                                shopping_v2=True, decision_version=2)
    decision.activate_semantic_authority()
    schema = decision.metadata_schema(require_decision=True)
    assert any(part.get('format') == 'uuid' for part in
               schema['properties']['explanation_source_run_id']['anyOf'])
    with pytest.raises(ValueError, match='only valid for explain_recommendation'):
        decision.accept_answer_metadata({'dialogue': {
            'decision_version': 2, 'intent': 'recommend', 'updates': {}, 'evidence': {},
            'revision_mode': None, 'revision_reference': None, 'revision_target': None,
            'explanation_source_run_id': str(T4.recommendation_source_run_id)}})
    assert decision.explanation_source_run_id is None and not decision.semantic_confirmed
    assert 'max_price_minor' not in decision.constraints
    legacy = DialogueDecision('继续推荐。', 'shopping', current_references())
    assert 'explanation_source_run_id' not in legacy.metadata_schema()['properties']
