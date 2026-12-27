"""Replay the actual V45 retained-position failure through the existing contracts."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ModelAnswer,
    ModelToolCall,
    UserMessage,
)
from ecommerce_agent.agent.models.dialogue import replacement_reference
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome, verify_shopping_answer
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_semantic_local_revision_v45 import SequenceSearch

FIXTURE = json.loads((Path(__file__).parent
    / 'fixtures/v45_public_negative_requirement_and_retention.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('message', [
    FIXTURE['message'],
    '第二款重新挑一个，第一和第三款继续留着。',
    '第二款重新挑一个并留下第一款和第三款。',
    '第一款留住，第三款换成别的，第二款保留。',
])
def test_retained_references_do_not_become_additional_replacement_targets(message: str) -> None:
    expected = 2 if '第三款换' in message else 1
    assert replacement_reference(message, 3, semantic_revision=True) == (True, expected)


@pytest.mark.parametrize(('message', 'expected'), [
    ('最后那件不留着了。', (True, 2)),
    ('第二款不要保留，第一款和第三款留下。', (True, 1)),
    ('第二款不再留着，其他款保持不变。', (True, 1)),
    ('不要重新挑第二款，第一和第三款留着。', (False, None)),
    ('第二款和第三款重新挑，第一款留着。', (True, None)),
    ('第二款不能留下，第一和第三款留住。', (True, 1)),
    ('第二款不可以保留，其他商品留下。', (True, 1)),
    ('第二款不得留住，第一和第三款留着。', (True, 1)),
    ('第二款不应该留着，其他商品保持不变。', (True, 1)),
])
def test_negated_retention_and_multiple_targets_remain_distinct(
    message: str, expected: tuple[bool, int | None],
) -> None:
    assert replacement_reference(message, 3, semantic_revision=True) == expected


def test_actual_first_public_answer_is_kept_when_the_only_changed_position_is_clear() -> None:
    previous = Presentation.model_validate(FIXTURE['previous'])
    saved = previous_outcome(previous)
    assert saved is not None
    payload = json.loads(next(e['content'] for e in FIXTURE['public_events']
                             if e['kind'] == 'answer'))
    payload.pop('dialogue', None)
    payload.pop('intent', None)
    observations = tuple(ToolSuccess.model_validate(r)
                         for r in FIXTURE['observations_reconstructed'])
    text, checked = verify_shopping_answer(json.dumps(payload, ensure_ascii=False), observations,
        intent='revise_recommendation', constraints=saved.constraints,
        preference_fields=saved.preference_fields, previous=previous,
        user_message=FIXTURE['message'], user_history=tuple(FIXTURE['user_history']),
        semantic_revision=True, requested_count=None)
    assert checked.data.outcome == 'verified', checked.data.issues
    assert [str(r.product_id) for r in checked.data.recommendations] == [
        r['product_id'] for r in payload['recommendations']]
    assert all(r['reason'] in text for r in payload['recommendations'])


@pytest.mark.asyncio
@pytest.mark.parametrize('empty', [False, True])
async def test_actual_native_sequence_preserves_the_set_or_current_facts_after_one_repair(
    empty: bool,
) -> None:
    previous = Presentation.model_validate(FIXTURE['previous'])
    saved = previous_outcome(previous)
    assert saved is not None
    refs = SessionReferences.model_validate({'selected_task': 'shopping',
        'selected_constraints': saved.constraints, 'preference_fields': saved.preference_fields,
        'candidate_product_ids': [r.product_id for r in saved.recommendations],
        'recommendation_source_run_id': saved.recommendation_source_run_id})
    responses: list[ModelToolCall | ModelAnswer] = []
    for event in FIXTURE['public_events']:
        if event['kind'] == 'tool':
            responses.append(ModelToolCall(request=ToolCallRequest.model_validate(event['request'])))
        else:
            payload = json.loads(event['content'])
            if empty:
                payload = {'outcome': 'needs_input', 'content': '还需要核对。',
                    'recommendations': [], 'dialogue': payload['dialogue']}
            responses.append(ModelAnswer(content=json.dumps(payload, ensure_ascii=False)))
    if empty:
        # The first real query already contains retained IDs and alternatives.
        # Supply no later, narrower query after the runtime closes this recall.
        responses = [responses[0], *responses[-2:]]
    provider = _SequenceProvider(*responses)
    observed = FIXTURE['observations_reconstructed'][:1 if empty else 2]
    tool = SequenceSearch([copy.deepcopy(r['output']) for r in observed])
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32768)
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65536))
    assert saved.summary
    # Use the actual prior user quote and saved public summary as completed history.
    history = (UserMessage(content=FIXTURE['user_history'][0]),
               AssistantMessage(content=saved.summary))
    result = await agent.run(run_id=RUN_ID, user_message=FIXTURE['message'], task_mode='shopping',
        history=history,
        references=refs, previous_recommendation=previous, tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert len(tool.calls) == (1 if empty else 2)
    if empty:
        assert task.outcome == 'unknown' and not task.recommendations
        assert 1 <= len(task.facts) <= 6
        assert len(provider.requests) == 3
        assert all(b.kind != 'product_search' for b in result.presentation.blocks)
    else:
        first_answer = json.loads(next(e['content'] for e in FIXTURE['public_events']
                                      if e['kind'] == 'answer'))
        # The native opening adds a fourth, unselected headphone. Its rejection
        # is correct; the checked three choices and their exact reasons survive.
        assert task.outcome == 'verified' and task.answer_origin == 'fallback', task.issues
        assert '轻行头戴耳机' not in result.answer
        assert [str(r.product_id) for r in task.recommendations] == [
            r['product_id'] for r in first_answer['recommendations']]
        assert all(r['reason'] in result.answer for r in first_answer['recommendations'])
        assert len(provider.requests) == 3
