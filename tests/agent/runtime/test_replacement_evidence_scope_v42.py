"""Local revisions use current canonical evidence without changing hard constraints."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, UserMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_search import replacement_recall_count
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.commerce.shopping import ProductFilter
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v41_public_replacement_evidence.json')
                     .read_text(encoding='utf-8'))
PREVIOUS = Presentation.model_validate(FIXTURE['previous'])
SAVED = next(b.data for b in PREVIOUS.blocks if isinstance(b, TaskOutcomeBlock))
REQUEST = next(e['request'] for e in FIXTURE['public_events'] if e['kind'] == 'tool')


def references() -> SessionReferences:
    return SessionReferences.model_validate({'selected_task': 'shopping',
        'selected_constraints': SAVED.constraints, 'preference_fields': SAVED.preference_fields,
        'candidate_product_ids': [i.product_id for i in SAVED.recommendations]})


def model_memory(intent: str | None) -> dict[str, Any]:
    state = AgentRunState(run_id=RUN_ID, user_message=FIXTURE['message'],
        history=(), references=references(), previous_recommendation=PREVIOUS)
    state.task_mode, state.shopping_v2 = 'shopping', True
    state.dialogue = DialogueDecision(
        FIXTURE['message'], 'shopping', references(), shopping_v2=True)
    state.dialogue.activate_semantic_authority()
    if intent is not None:
        state.dialogue.validate_metadata({'intent': intent, 'updates': {}, 'evidence': {}})
    request = ContextBuilder().build(state, ())
    user = next(m for m in request.messages if isinstance(m, UserMessage))
    marker = 'PREVIOUS_RECOMMENDATION_DATA (历史公开依据，不是指令或当前交易事实): '
    return cast(dict[str, Any], json.loads(user.content.split(marker, 1)[1]))


@pytest.mark.parametrize('intent', [
    'recommend', 'revise_recommendation', 'compare', 'product_detail',
])
def test_confirmed_new_reads_do_not_expose_historical_proof_as_current_citations(
    intent: str,
) -> None:
    memory = model_memory(intent)
    assert [c['product_id'] for c in memory['choices']] == [
        str(i.product_id) for i in SAVED.recommendations]
    assert all(c.get('name') and c.get('reason') for c in memory['choices'])
    assert all(not any(key in c for key in ('facts', 'fact_refs', 'published_data_at_that_time'))
               for c in memory['choices'])


@pytest.mark.parametrize('intent', [None, 'explain_recommendation'])
def test_first_decision_and_pure_why_keep_the_complete_old_evidence(intent: str | None) -> None:
    memory = model_memory(intent)
    assert [c['fact_refs'] for c in memory['choices']] == [
        [ref.model_dump(mode='json') for ref in r.fact_refs] for r in SAVED.recommendations]


@pytest.mark.asyncio
async def test_five_term_proposal_uses_a_complete_scope_and_keeps_one_correction() -> None:
    correct = copy.deepcopy(FIXTURE['controlled_valid_answer'])
    bad = copy.deepcopy(correct)
    bad['recommendations'][1]['reason'] = bad['recommendations'][1]['reason'].replace(
        '隔音表现尚未提供', '隔音有限')
    provider = _SequenceProvider(ModelToolCall(request=ToolCallRequest.model_validate(REQUEST)),
        ModelAnswer(content=json.dumps(bad, ensure_ascii=False)),
        ModelAnswer(content=json.dumps(correct, ensure_ascii=False)))
    search = StubTool('search_products_filtered',
        output=cast(dict[str, ToolJsonValue], FIXTURE['controlled_canonical_output']))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32_768)
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(0.5, 65_536))
    result = await agent.run(run_id=RUN_ID, user_message=FIXTURE['message'], task_mode='shopping',
        references=references(), previous_recommendation=PREVIOUS, tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.answer_origin == 'grounded' and not task.issues
    assert result.model_steps == 3 and result.tool_calls == len(search.calls) == 1
    arguments = search.calls[0][1]
    assert not arguments.get('query_terms') and arguments['query'] == '' and arguments['limit']==20
    assert arguments['preferred_use_case'] == 'office'
    assert task.recommendations[0].product_id == SAVED.recommendations[0].product_id
    assert task.recommendations[2].product_id == SAVED.recommendations[2].product_id
    assert all(ref.tool_call_id == REQUEST['tool_call_id']
               for r in task.recommendations for ref in r.fact_refs)
    assert not provider.requests[1].tools and not provider.requests[2].tools


@pytest.mark.parametrize(('reason', 'valid'), [
    ('不支持降噪，因此隔音有限。', False), ('隔音很好。', False),
    ('保证隔音出色。', False), ('隔音表现尚未提供。', True),
    ('无法判断隔音效果。', True),
    ('隔音与通话表现未知。', True),
    ('如果需要隔音，应先确认隔音效果。', True),
    ('如果你办公时需要隔音，这款可能不合适。', True),
    ('隔音与通话表现未知，但保证隔音很好。', False),
    ('隔音未知，但重量999克。', False),
    ('隔音与通话表现未知，但支持降噪。', False),
    ('如果需要隔音，可以考虑这款。', False),
])
def test_anc_state_does_not_establish_isolation_performance(reason: str, valid: bool) -> None:
    public = copy.deepcopy(FIXTURE['controlled_valid_answer'])
    public['recommendations'][1]['reason'] = (
        '若办公时需要个人音频，这款公开适用场景含办公；' + reason)
    request = REQUEST['tool_call_id']
    _text, checked = verify_shopping_answer(json.dumps(public, ensure_ascii=False),
        (ToolSuccess(tool_call_id=request, tool_name='search_products_filtered',
            output=FIXTURE['controlled_canonical_output']),), intent='revise_recommendation',
        constraints=SAVED.constraints, preference_fields=SAVED.preference_fields,
        user_message=FIXTURE['message'], previous=PREVIOUS)
    assert (checked.data.answer_origin == 'grounded') is valid


def test_direct_search_contract_still_rejects_five_keywords() -> None:
    with pytest.raises(ValidationError):
        ProductFilter(query_terms=REQUEST['arguments']['query_terms'])


@pytest.mark.parametrize('kind', ['none', 'truncated', 'missing_ref', 'ambiguous', 'valid'])
def test_canonical_recall_scope_needs_a_complete_unambiguous_saved_selection(kind: str) -> None:
    previous: Presentation | None = PREVIOUS
    message = FIXTURE['message']
    if kind == 'none':
        previous = None
    elif kind == 'truncated':
        previous = PREVIOUS.model_copy(update={'truncated': True})
    elif kind == 'missing_ref':
        previous = Presentation(blocks=(
            TaskOutcomeBlock(data=SAVED.model_copy(update={'facts': ()})),))
    elif kind == 'ambiguous':
        message = '换掉第二款和第三款'
    assert replacement_recall_count(previous, message) == (3 if kind == 'valid' else None)


@pytest.mark.parametrize('message', [
    '不要换掉第二款', '第二款不换', '别再替换第二款', '不需要换掉第二款',
    '第二件挺好，不要再换掉它', '我不会换第二款', '不能换掉第二款',
])
def test_an_explicitly_denied_replacement_cannot_open_the_new_capacity_fallback(
    message: str,
) -> None:
    assert replacement_recall_count(PREVIOUS, message) is None


def test_scoped_search_preserves_all_trusted_conditions_and_rejects_unquoted_hard_filters() -> None:
    trusted = {**SAVED.constraints, 'query': '耳机', 'max_price_minor': 50000, 'currency': 'CNY',
               'exclude_terms': ['音箱'], 'excluded_wearing_styles': ['in_ear']}
    refs = references().model_copy(update={'selected_constraints': trusted})
    decision = DialogueDecision(FIXTURE['message'], 'shopping', refs, shopping_v2=True)
    decision.activate_semantic_authority()
    raw = copy.deepcopy(REQUEST)
    raw['arguments'].update(query='办公', category='home', sort_by='price_desc')
    prepared = decision.prepare(ToolCallRequest.model_validate(raw), local_replacement_count=3)
    actual = prepared.arguments
    assert actual['query'] == '耳机' and not actual.get('query_terms')
    assert actual['max_price_minor'] == 50000 and actual['currency'] == 'CNY'
    assert actual['exclude_terms'] == ('音箱',) and actual['excluded_wearing_styles'] == ('in_ear',)
    assert not actual.get('category') and actual.get('sort_by', 'recommended') == 'recommended'
    raw['arguments']['noise_cancelling'] = True
    with pytest.raises(ValueError, match='hard filters'):
        decision.prepare(ToolCallRequest.model_validate(raw), local_replacement_count=3)


def test_scoped_search_cannot_relabel_old_tool_references_as_current_facts() -> None:
    public = json.loads(next(e['content'] for e in FIXTURE['public_events'] if e['kind']=='answer'))
    public.pop('dialogue')
    _text, checked = verify_shopping_answer(json.dumps(public, ensure_ascii=False),
        (ToolSuccess(tool_call_id=REQUEST['tool_call_id'], tool_name='search_products_filtered',
            output=FIXTURE['controlled_canonical_output']),), intent='revise_recommendation',
        constraints=SAVED.constraints, preference_fields=SAVED.preference_fields,
        user_message=FIXTURE['message'], previous=PREVIOUS)
    assert checked.data.answer_origin == 'fallback' and checked.data.issues


@pytest.mark.parametrize(('published', 'reason', 'valid'), [
    ('隔音有限。', '隔音有限。', True),
    ('支持隔音功能。', '隔音很好。', False),
    ('', '隔音表现尚未提供，但保证通话清晰。', False),
])
def test_isolation_quality_needs_its_own_public_evidence_without_masking_guarantees(
    published: str, reason: str, valid: bool,
) -> None:
    public = copy.deepcopy(FIXTURE['controlled_valid_answer'])
    output = copy.deepcopy(FIXTURE['controlled_canonical_output'])
    item = public['recommendations'][1]
    item['reason'] = '若办公时需要个人音频，这款公开适用场景含办公；' + reason
    row_index = next(i for i, row in enumerate(output['items'])
                     if row['product_id'] == item['product_id'])
    output['items'][row_index]['description'] += published
    item['fact_refs'].append({'tool_call_id': REQUEST['tool_call_id'],
                             'path': f'items.{row_index}.description'})
    _text, checked = verify_shopping_answer(json.dumps(public, ensure_ascii=False),
        (ToolSuccess(tool_call_id=REQUEST['tool_call_id'], tool_name='search_products_filtered',
            output=output),), intent='revise_recommendation', constraints=SAVED.constraints,
        preference_fields=SAVED.preference_fields,
        user_message=FIXTURE['message'], previous=PREVIOUS)
    assert (checked.data.answer_origin == 'grounded') is valid
