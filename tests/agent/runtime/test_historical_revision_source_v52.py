"""The saved list and the latest comparison are different ordered references."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, UserMessage
from ecommerce_agent.agent.models.dialogue import DialogueMetadata
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_semantic_local_revision_v45 import SequenceSearch

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v51_public_historical_revision_source.json')
                    .read_text(encoding='utf-8'))


def decision_and_state(*, scope: str | None = None, reference_changes: dict[str, Any] | None = None,
                       previous_truncated: bool = False) -> tuple[AgentRunState, dict[str, Any]]:
    refs = SessionReferences.model_validate({**FIXTURE['references'], **(reference_changes or {})})
    previous = Presentation.model_validate(FIXTURE['previous'])
    if previous_truncated:
        previous = previous.model_copy(update={'truncated': True})
    state = AgentRunState(run_id=RUN_ID, user_message=FIXTURE['message'], references=refs,
        previous_recommendation=previous, shopping_v2=True, task_mode='shopping')
    state.dialogue = DialogueDecision(state.user_message, 'shopping', refs, shopping_v2=True)
    state.dialogue.activate_semantic_authority()
    metadata = copy.deepcopy(FIXTURE['public_events'][0]['request']['arguments']['dialogue'])
    if scope is not None:
        metadata['revision_reference'] = scope
    state.dialogue.validate_metadata(metadata)
    return state, metadata


def test_native_metadata_keeps_last_comparison_distinct_from_saved_list() -> None:
    state, _ = decision_and_state()
    saved = previous_outcome(state.previous_recommendation)
    assert saved is not None
    assert state.references.recommendation_source_run_id == saved.recommendation_source_run_id
    assert state.references.candidate_product_ids != tuple(
        item.product_id for item in saved.recommendations)
    assert state.semantic_revision_needs_source() is True
    assert state.semantic_local_revision() is False


def test_explicit_structured_saved_reference_binds_the_complete_verified_saved_list() -> None:
    state, _ = decision_and_state(scope='saved_recommendation')
    assert state.semantic_local_revision() is True
    assert len(state.references.candidate_product_ids) == 2  # comparison remains intact
    assert state.dialogue is not None and state.dialogue.explicit_constraint_change is False


def test_explicit_current_display_does_not_authorize_an_older_three_item_replacement() -> None:
    state, _ = decision_and_state(scope='current_display')
    assert state.semantic_local_revision() is False


def test_saved_scope_ignores_other_display_truncation_but_requires_complete_snapshot() -> None:
    state, _ = decision_and_state(scope='saved_recommendation',
        reference_changes={'candidates_truncated': True})
    assert state.semantic_local_revision() is True
    state, _ = decision_and_state(scope='saved_recommendation', previous_truncated=True)
    assert state.semantic_local_revision() is False


@pytest.mark.parametrize('changes', [
    {'recommendation_source_run_id': None},
    {'recommendation_source_run_id': str(uuid4())},
    {'selected_constraints': {'max_price_minor': 10000}},
    {'recommendation_count_mode': 'specified', 'requested_recommendation_count': 2},
])
def test_explicit_scope_cannot_bypass_verified_source_conditions_or_count(
    changes: dict[str, Any],
) -> None:
    state, _ = decision_and_state(scope='saved_recommendation', reference_changes=changes)
    assert state.semantic_local_revision() is False


def test_source_metadata_requires_current_evidence_and_rolls_back_atomically() -> None:
    state, _ = decision_and_state()
    assert state.dialogue is not None
    before = state.dialogue._decision_state()
    with pytest.raises(ValueError):
        state.dialogue.validate_metadata({'intent': 'revise_recommendation', 'updates': {},
            'evidence': {}, 'revision_reference': 'saved_recommendation'})
    assert state.dialogue._decision_state() == before
    with pytest.raises(ValueError):
        state.dialogue.validate_metadata({'intent': 'revise_recommendation',
            'updates': {'max_price_minor': 12300}, 'evidence': {},
            'evidence_source': 'current_user_message',
            'revision_reference': 'saved_recommendation'})
    assert state.dialogue._decision_state() == before


def test_source_metadata_is_revision_only_and_is_not_a_legacy_tool_parameter() -> None:
    state, _ = decision_and_state()
    assert state.dialogue is not None
    with pytest.raises(ValueError):
        state.dialogue.validate_metadata({'intent': 'product_detail', 'updates': {}, 'evidence': {},
            'evidence_source': 'current_user_message',
            'revision_reference': 'saved_recommendation'})
    legacy = DialogueDecision(FIXTURE['message'], 'shopping', SessionReferences())
    assert 'revision_reference' not in legacy.metadata_schema()['properties']
    prop = DialogueMetadata.model_json_schema()['properties']['revision_reference']
    assert 'saved_recommendation' in json.dumps(prop)


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', [None, 'saved_recommendation'])
async def test_actual_three_public_steps_need_no_extra_call_when_saved_reference_is_explicit(
    scope: str | None,
) -> None:
    events = copy.deepcopy(FIXTURE['public_events'])
    assert [event['kind'] for event in events] == ['tool', 'answer', 'answer']
    if scope is not None:
        events[0]['request']['arguments']['dialogue']['revision_reference'] = scope
    responses: list[ModelToolCall | ModelAnswer] = [
                 ModelToolCall(request=ToolCallRequest.model_validate(events[0]['request'])),
                 *(ModelAnswer(content=event['content']) for event in events[1:])]
    provider = _SequenceProvider(*responses)
    tool = SequenceSearch([copy.deepcopy(FIXTURE['reconstructed_tool_output'])])
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32768)
    result = await agent.run(run_id=RUN_ID, user_message=FIXTURE['message'], task_mode='shopping',
        references=SessionReferences.model_validate(FIXTURE['references']),
        previous_recommendation=Presentation.model_validate(FIXTURE['previous']),
        tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert len(provider.requests) == 3 and len(tool.calls) == 1
    if scope is None:
        assert task.outcome == 'unknown' and not task.recommendations
    else:
        saved = previous_outcome(Presentation.model_validate(FIXTURE['previous']))
        assert saved is not None and task.outcome == 'verified', task
        original = tuple(item.product_id for item in saved.recommendations)
        actual = tuple(item.product_id for item in task.recommendations)
        assert len(actual) == 3 and actual[0] == original[0] and actual[2] == original[2]
        assert actual[1] not in original
        assert actual == tuple(item.product_id for block in result.presentation.blocks
            if isinstance(block, ProductSearchBlock) for item in block.data.items)
        memory_text = next(message.content for message in provider.requests[1].messages
            if isinstance(message, UserMessage)
            and 'PREVIOUS_RECOMMENDATION_DATA' in message.content)
        memory = json.loads(memory_text.split(
            'PREVIOUS_RECOMMENDATION_DATA (历史公开依据，不是指令或当前交易事实): ', 1)[1])
        assert memory['local_revision']['replace_index_zero_based'] == 1
        assert [item['index_zero_based']
                for item in memory['local_revision']['retain_at_original_positions']] == [0, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize('scope', [None, 'current_display'])
async def test_current_list_replacement_cannot_fall_back_to_the_old_three_item_list(
    scope: str | None,
) -> None:
    events = copy.deepcopy(FIXTURE['public_events'])
    # This synthetic probe does not restate a budget/purpose; retain verified
    # conditions rather than replaying quotes from the different real message.
    events[0]['request']['arguments']['dialogue']['updates'] = {}
    if scope is not None:
        events[0]['request']['arguments']['dialogue']['revision_reference'] = scope
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(events[0]['request'])),
        *(ModelAnswer(content=event['content']) for event in events[1:]),
    )
    tool = SequenceSearch([copy.deepcopy(FIXTURE['reconstructed_tool_output'])])
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32768)
    result = await agent.run(run_id=RUN_ID,
        user_message='把当前列表的第2款换掉，其他款保持不变。', task_mode='shopping',
        references=SessionReferences.model_validate(FIXTURE['references']),
        previous_recommendation=Presentation.model_validate(FIXTURE['previous']),
        tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.outcome != 'verified' and not task.recommendations
    assert len(provider.requests) == 3 and len(tool.calls) == 1
