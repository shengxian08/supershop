"""Existing runtime entry points reproduce the actual V44 semantic-scope failure."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, UserMessage
from ecommerce_agent.agent.models.dialogue import replacement_reference
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import (
    _unsupported_capability_use,
    previous_outcome,
)
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE = json.loads((Path(__file__).parent
                     / 'fixtures/v44_public_revision_and_quality_absence.json')
                    .read_text(encoding='utf-8'))


class SequenceSearch(StubTool):
    def __init__(self, outputs: list[dict[str, Any]]) -> None:
        super().__init__('search_products_filtered', output=outputs[0])
        self.outputs = outputs

    async def invoke(self, **kwargs: Any) -> Any:
        self.output = self.outputs[min(len(self.calls), len(self.outputs) - 1)]
        return await super().invoke(**kwargs)


async def run_revision(
    variant: str = 'success', *, reference_changes: dict[str, Any] | None = None,
    message: str | None = None, previous_truncated: bool = False,
) -> tuple[Any, _SequenceProvider, SequenceSearch]:
    case = FIXTURE['cases']['revision']
    previous = Presentation.model_validate(case['previous'])
    saved = previous_outcome(previous)
    assert saved is not None
    reference_data = {'selected_task': 'shopping',
        'selected_constraints': saved.constraints, 'preference_fields': saved.preference_fields,
        'candidate_product_ids': [r.product_id for r in saved.recommendations],
        'recommendation_source_run_id': saved.recommendation_source_run_id}
    reference_data.update(reference_changes or {})
    refs = SessionReferences.model_validate(reference_data)
    if previous_truncated:
        previous = previous.model_copy(update={'truncated': True})
    calls = [ModelToolCall(request=ToolCallRequest.model_validate(e['request']))
             for e in case['public_events'] if e['kind'] == 'tool'][:2]
    good = copy.deepcopy(case['controlled_successful_replacement'])
    responses: list[ModelToolCall | ModelAnswer] = list(calls)
    if variant in {'abstain', 'spent'}:
        responses.append(ModelAnswer(content=next(e['content'] for e in case['public_events']
                                                  if e['kind'] == 'answer')))
    elif variant == 'wrong_position':
        bad = copy.deepcopy(good)
        bad['recommendations'][0], bad['recommendations'][1] = (
            bad['recommendations'][1], bad['recommendations'][0])
        responses.append(ModelAnswer(content=json.dumps(bad, ensure_ascii=False)))
    if variant == 'spent':
        invalid = copy.deepcopy(next(e['request'] for e in case['public_events']
                                      if e['kind'] == 'tool'))
        invalid['tool_call_id'] = 'invalid-current-quote'
        invalid['arguments']['dialogue']['evidence'] = {'selection': 'not in this user message'}
        responses.insert(0, ModelToolCall(request=ToolCallRequest.model_validate(invalid)))
    responses.append(ModelAnswer(content=json.dumps(good, ensure_ascii=False)))
    provider = _SequenceProvider(*responses)
    tool = SequenceSearch([copy.deepcopy(v['output'])
                           for v in case['observations_reconstructed'][:2]])
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32768)
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=message or case['message'],
        task_mode='shopping',
        references=refs, previous_recommendation=previous, tool_context=TOOL_CONTEXT)
    return result, provider, tool


@pytest.mark.asyncio
async def test_semantic_revision_and_unique_middle_close_the_complete_current_query() -> None:
    result, provider, tool = await run_revision()
    assert isinstance(result, AgentRunSuccess), result
    assert len(tool.calls) == 2 and len(provider.requests) == 3
    assert not provider.requests[2].tools
    assert provider.requests[2].output_format == 'json_object'
    memory_text = next(m.content for m in provider.requests[2].messages
                       if isinstance(m, UserMessage)
                       and 'PREVIOUS_RECOMMENDATION_DATA' in m.content)
    memory = json.loads(memory_text.split(
        'PREVIOUS_RECOMMENDATION_DATA (历史公开依据，不是指令或当前交易事实): ', 1,
    )[1])
    scope = memory['local_revision']
    assert scope['replace_index_zero_based'] == 1 and scope['list_size'] == 3
    assert [r['index_zero_based'] for r in scope['retain_at_original_positions']] == [0, 2]
    assert scope['conditions'] == {'use_case': 'office'}


@pytest.mark.asyncio
@pytest.mark.parametrize('variant', ['wrong_position', 'abstain'])
async def test_complete_local_task_uses_the_existing_correction_instead_of_a_wrong_or_empty_set(
    variant: str,
) -> None:
    result, provider, tool = await run_revision(variant)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    wanted = FIXTURE['cases']['revision']['controlled_successful_replacement']['recommendations']
    assert [str(r.product_id) for r in task.recommendations] == [r['product_id'] for r in wanted]
    assert task.outcome == 'verified' and task.answer_origin == 'grounded'
    assert len(provider.requests) == 4 and len(tool.calls) == 2


@pytest.mark.asyncio
async def test_spent_correction_never_adds_an_attempt_or_fabricates_a_selected_set() -> None:
    result, provider, tool = await run_revision('spent')
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert not task.recommendations and task.outcome == 'unknown'
    assert len(provider.requests) == 4 and len(tool.calls) == 2


def test_one_replacement_is_not_the_whole_list_count_after_semantic_revision() -> None:
    case = FIXTURE['cases']['revision']
    decision = DialogueDecision(case['message'], 'shopping', SessionReferences(), shopping_v2=True)
    decision.activate_semantic_authority()
    request = copy.deepcopy(next(e['request'] for e in case['public_events']
                                 if e['kind'] == 'tool'))
    request['arguments']['dialogue']['updates'] = {'requested_count': 1}
    with pytest.raises(ValueError, match=r'whole-list|replacement|count'):
        decision.prepare(ToolCallRequest.model_validate(request))


def test_actual_corrected_comparison_preserves_coordinated_unknown_qualities() -> None:
    case = FIXTURE['cases']['comparison']
    proposed = copy.deepcopy(next(e['request'] for e in case['public_events']
                                  if e['kind'] == 'tool'))
    proposed['arguments'].pop('dialogue', None)
    proposed['arguments'].pop('interaction', None)
    request = ToolCallRequest.model_validate(proposed)
    observed = ToolSuccess.model_validate(case['observations_reconstructed'][0])
    content = [e['content'] for e in case['public_events'] if e['kind'] == 'answer'][1]
    prepared_answer = json.loads(content)
    # The runtime validates and removes its decision metadata before answer verification.
    prepared_answer.pop('dialogue', None)
    content = json.dumps(prepared_answer, ensure_ascii=False)
    task = next(b['data'] for b in case['presentation']['blocks'] if b['kind'] == 'agent_task')
    text, checked = verify_shopping_comparison(content, (observed,), requests=(request,),
        constraints=task['constraints'], structured_response_requested=True)
    assert checked.data.comparison_details is not None, checked.data.issues
    assert checked.data.answer_origin == 'grounded' and not checked.data.issues
    assert all(r['reason'] in text for r in json.loads(content)['comparison']['groups'][0]['items'])


@pytest.mark.parametrize(('message', 'count', 'expected'), [
    ('中间那件重新挑一个，其余两个的位置和商品都保留。', 3, (True, 1)),
    ('头一件重新挑一个，最后那件保留。', 3, (True, 0)),
    ('最后那件重挑，中间那件不动。', 3, (True, 2)),
    ('第二款不适合，其他的保留。', 3, (True, 1)),
    ('不要重新挑第二款。', 3, (False, None)),
    ('中间那件先别动。', 3, (False, None)),
    ('最后那件不保留。', 3, (True, 2)),
    ('中间两件重新挑。', 5, (True, None)),
    ('中间重新挑一件。', 4, (True, None)),
    ('第一款和第三款重新挑。', 3, (True, None)),
    ('第二十一款重新挑。', 20, (True, None)),
    ('第二款重新挑一个并保留第一款和第三款。', 3, (True, 1)),
    ('第二款重新挑一个;第一款保留;第三款不动。', 3, (True, 1)),
])
def test_checked_revision_only_binds_a_unique_unpreserved_position(
    message: str, count: int, expected: tuple[bool, int | None],
) -> None:
    assert replacement_reference(message, count, semantic_revision=True) == expected


@pytest.mark.parametrize('changed', [
    'none', 'missing_source', 'other_source', 'comparison_subset', 'truncated',
    'previous_truncated', 'changed_conditions', 'whole_list_resize', 'unconfirmed', 'flag_off',
])
def test_semantic_scope_requires_current_complete_source_and_checked_unchanged_conditions(
    changed: str,
) -> None:
    case = FIXTURE['cases']['revision']
    previous = Presentation.model_validate(case['previous'])
    saved = previous_outcome(previous)
    assert saved is not None
    ids = [str(r.product_id) for r in saved.recommendations]
    data: dict[str, Any] = {
        'selected_task': 'shopping', 'selected_constraints': saved.constraints,
        'preference_fields': saved.preference_fields, 'candidate_product_ids': ids,
        'recommendation_source_run_id': str(saved.recommendation_source_run_id),
    }
    if changed == 'missing_source':
        data.pop('recommendation_source_run_id')
    elif changed == 'other_source':
        data['recommendation_source_run_id'] = str(RUN_ID)
    elif changed == 'comparison_subset':
        data['candidate_product_ids'] = ids[1:]
    elif changed == 'truncated':
        data['candidates_truncated'] = True
    elif changed == 'previous_truncated':
        previous = previous.model_copy(update={'truncated': True})
    refs = SessionReferences.model_validate(data)
    state = AgentRunState(run_id=RUN_ID, user_message=case['message'], references=refs,
        task_mode='shopping', previous_recommendation=previous, shopping_v2=changed != 'flag_off')
    decision = DialogueDecision(case['message'], 'shopping', refs, shopping_v2=True)
    decision.activate_semantic_authority()
    request = next(e['request'] for e in case['public_events'] if e['kind'] == 'tool')
    decision.prepare(ToolCallRequest.model_validate(request))
    if changed == 'changed_conditions':
        decision.constraints['max_price_minor'] = 10000
    elif changed == 'whole_list_resize':
        decision.requested_count = 1
    elif changed == 'unconfirmed':
        decision.semantic_confirmed = False
    state.dialogue = decision
    assert state.semantic_local_revision() is (changed == 'none')


@pytest.mark.parametrize(('text', 'unsupported'), [
    ('隔音表现与佩戴舒适评测均未提供', False),
    ('麦克风通话表现和佩戴舒适评测未提供', False),
    ('隔音效果与通话质量都未提供', False),
    ('通话功能与佩戴舒适评测均未提供', True),
    ('通话与隔音效果未提供', True),
    ('保证通话表现与佩戴舒适评测均未提供', True),
    ('隔音表现很好，佩戴舒适评测未提供', True),
])
def test_quality_absence_never_hides_a_known_function_or_an_unsupported_guarantee(
    text: str, unsupported: bool,
) -> None:
    subjects: list[dict[str, object]] = [
        {'name': '测试耳机', 'description': '支持语音通话和隔音。'},
    ]
    assert _unsupported_capability_use(text, subjects) is unsupported


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', [
    'missing_source', 'other_source', 'display_reordered', 'candidates_truncated',
    'previous_truncated', 'negated_target',
])
async def test_declining_a_semantic_binding_never_admits_a_wrong_final_recommendation(
    boundary: str,
) -> None:
    saved = previous_outcome(Presentation.model_validate(FIXTURE['cases']['revision']['previous']))
    assert saved is not None
    ids = [r.product_id for r in saved.recommendations]
    changes: dict[str, Any] = {}
    if boundary == 'missing_source':
        changes['recommendation_source_run_id'] = None
    elif boundary == 'other_source':
        changes['recommendation_source_run_id'] = RUN_ID
    elif boundary == 'display_reordered':
        changes['candidate_product_ids'] = [ids[1], ids[0], ids[2]]
    elif boundary == 'candidates_truncated':
        changes['candidates_truncated'] = True
    result, provider, tool = await run_revision('wrong_position', reference_changes=changes,
        previous_truncated=boundary == 'previous_truncated',
        message='不要重新挑第二款，其余商品和位置都保留。'
        if boundary == 'negated_target' else None)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == 'unknown' and not task.recommendations
    assert len(provider.requests) <= 4 and len(tool.calls) == 2


@pytest.mark.asyncio
async def test_same_clause_keep_targets_do_not_cancel_the_only_changed_position() -> None:
    result, provider, tool = await run_revision('wrong_position',
        message='第二款重新挑一个并保留第一款和第三款。')
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == 'verified'
    assert [str(r.product_id) for r in task.recommendations] == [
        r['product_id'] for r in FIXTURE['cases']['revision']['controlled_successful_replacement'][
            'recommendations']]
    assert len(provider.requests) == 4 and len(tool.calls) == 2


@pytest.mark.asyncio
async def test_failed_repair_keeps_bounded_current_facts_without_inventing_a_selected_set() -> None:
    from ecommerce_agent.agent.runtime.task_results import _read

    result, provider, tool = await run_revision('spent')
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == 'unknown' and not task.recommendations
    assert 1 <= len(task.facts) <= 6
    outputs = {row['tool_call_id']: row['output'] for row in
               FIXTURE['cases']['revision']['observations_reconstructed'][:2]}
    assert all(_read(outputs[f.tool_call_id], f.path) == f.value for f in task.facts)
    assert all(b.kind != 'product_search' for b in result.presentation.blocks)
    assert len(provider.requests) == 4 and len(tool.calls) == 2
