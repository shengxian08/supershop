"""Public generic revision probes; no unseen acceptance data is used here."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from typing import Any

import jsonschema  # type: ignore[import-untyped]
import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, UserMessage
from ecommerce_agent.agent.models.dialogue import DialogueMetadata, replacement_reference
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, to_mutable_json_object
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_historical_revision_source_v52 import FIXTURE
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, options, runtime
from tests.agent.runtime.test_semantic_local_revision_v45 import SequenceSearch


def public_state(message: str, **changes: Any) -> AgentRunState:
    previous = Presentation.model_validate(copy.deepcopy(FIXTURE['previous']))
    saved = previous_outcome(previous)
    assert saved is not None
    references = SessionReferences.model_validate({
        **copy.deepcopy(FIXTURE['references']),
        'candidate_product_ids': [item.product_id for item in saved.recommendations],
        **changes,
    })
    state = AgentRunState(run_id=RUN_ID, user_message=message, references=references,
        previous_recommendation=previous, shopping_v2=True, task_mode='shopping')
    state.dialogue = DialogueDecision(message, 'shopping', references, shopping_v2=True)
    state.dialogue.activate_semantic_authority()
    return state


def test_budget_reselection_motive_does_not_require_a_local_target_source() -> None:
    state = public_state('第一款太贵了，把每件预算改成200元，三款都重新选。')
    assert state.dialogue is not None
    state.dialogue.validate_metadata({'intent': 'revise_recommendation',
        'updates': {'max_price_minor': 20000}, 'evidence': {},
        'evidence_source': 'current_user_message'})
    assert state.dialogue.constraints['max_price_minor'] == 20000
    assert state.semantic_revision_needs_source() is False
    assert state.semantic_local_revision() is False


def test_saved_round_number_is_not_the_product_replacement_target() -> None:
    assert replacement_reference(
        '回到第1轮的三款推荐，只替换第2款，其余两款保持原样。', 3, semantic_revision=True,
    ) == (True, 1)


def strict_state(message: str, **changes: Any) -> AgentRunState:
    state = public_state(message, **changes)
    state.dialogue = DialogueDecision(message, 'shopping', state.references, shopping_v2=True,
                                     decision_version=2)
    state.dialogue.activate_semantic_authority()
    return state


def metadata(mode: str | None = 'replace_one', *, target: object = None,
             reference: str | None = 'saved_recommendation',
             intent: str = 'revise_recommendation', **extra: Any) -> dict[str, Any]:
    return {'decision_version': 2, 'intent': intent, 'updates': {}, 'evidence': {},
            'evidence_source': 'current_user_message', 'revision_mode': mode,
            'revision_reference': reference, 'revision_target': target, **extra}


ROUND_MESSAGE = '回到第1轮的三款推荐，只替换第2款，其余两款保持原样。'
TARGET = {'position': 2, 'quote': '只替换第2款'}


def test_protocol_two_uses_the_mode_for_whole_budget_reselection() -> None:
    state = strict_state('第一款太贵了，把每件预算改成200元，三款都重新选。')
    assert state.dialogue is not None
    state.dialogue.validate_metadata(metadata('reselect', reference=None,
        updates={'max_price_minor': 20000}))
    state.validate_revision_source()
    assert state.semantic_revision_needs_source() is False
    assert state.semantic_local_revision() is False
    plan = state.revision_plan()
    assert plan is not None and plan.mode == 'reselect'


@pytest.mark.parametrize(('quote', 'position'), [
    ('只替换第2款', 2), ('中间那件重新挑一个', 2), ('最后那件重新挑一个', 3),
    ('暖光阅读台灯换一个', 2),
])
def test_protocol_two_binds_target_quote_within_the_declared_complete_source(
    quote: str, position: int,
) -> None:
    state = strict_state('回到第1轮的三款推荐，' + quote + '，其余商品和位置保持原样。')
    assert state.dialogue is not None
    state.dialogue.validate_metadata(metadata(target={'position': position, 'quote': quote}))
    state.validate_revision_source()
    plan = state.revision_plan()
    assert plan is not None and plan.source_valid and plan.target_index == position - 1
    assert state.semantic_local_revision()


@pytest.mark.parametrize('change', [
    {'decision_version': 1}, {'decision_version': True}, {'revision_mode': None},
    {'revision_mode': 'invented'}, {'revision_target': None}, {'revision_reference': None},
    {'revision_target': {'position': 1, 'quote': '只替换第2款'}},
    {'revision_target': {'position': 21, 'quote': '只替换第2款'}},
    {'revision_target': {'position': True, 'quote': '只替换第2款'}},
    {'revision_target': {'position': 2, 'quote': '历史里说过的第2款'}},
    {'revision_mode': 'reselect', 'revision_target': TARGET},
    {'revision_mode': 'replace_all', 'revision_target': TARGET},
    {'intent': 'explain_recommendation'},
])
def test_protocol_two_rejects_invalid_contract_atomically(change: dict[str, Any]) -> None:
    state = strict_state(ROUND_MESSAGE)
    assert state.dialogue is not None
    before = state.dialogue._decision_state()
    with pytest.raises(ValueError), state.dialogue.metadata_transaction():
        state.dialogue.validate_metadata({**metadata(target=TARGET), **change})
        state.validate_revision_source()
    assert state.dialogue._decision_state() == before


@pytest.mark.parametrize(('message', 'target'), [
    ('不要替换第2款，其余也不动。', {'position': 2, 'quote': '第2款'}),
    ('第2款不要重新挑，其余保持。', {'position': 2, 'quote': '第2款'}),
    ('暖光阅读台灯不要换，其他也不动。', {'position': 2, 'quote': '暖光阅读台灯'}),
    ('回到第2轮的推荐，只替换第1款。', {'position': 2, 'quote': '第2轮'}),
    ('第一款和第三款重新挑。', {'position': 1, 'quote': '第一款和第三款重新挑'}),
    ('把它换掉。', {'position': 2, 'quote': '把它换掉'}),
    ('不是第2款，我要换的是第3款。', {'position': 2, 'quote': '第2款'}),
    ('第2款不是要换的商品，换第3款。', {'position': 2, 'quote': '第2款'}),
])
def test_protocol_two_does_not_authorize_denied_or_ambiguous_targets(
    message: str, target: dict[str, Any],
) -> None:
    state = strict_state(message)
    assert state.dialogue is not None
    with pytest.raises(ValueError), state.dialogue.metadata_transaction():
        state.dialogue.validate_metadata(metadata(target=target))
        state.validate_revision_source()
    assert state.dialogue.semantic_confirmed is False


@pytest.mark.parametrize('change', [
    {'candidates_truncated': True}, {'recommendation_source_run_id': None},
    {'recommendation_source_run_id': '00000000-0000-0000-0000-000000000001'},
    {'candidate_product_ids': FIXTURE['references']['candidate_product_ids']},
])
def test_protocol_two_current_display_cannot_edit_another_or_incomplete_list(
    change: dict[str, Any],
) -> None:
    state = strict_state('只替换第2款，其余保持原样。', **change)
    assert state.dialogue is not None
    state.dialogue.validate_metadata(metadata(reference='current_display', target=TARGET))
    with pytest.raises(ValueError):
        state.validate_revision_source()
    assert state.semantic_local_revision() is False


def test_protocol_two_cannot_replace_one_after_changing_the_retained_conditions() -> None:
    state = strict_state('只替换第2款，预算改成200元，其余保持原样。')
    assert state.dialogue is not None
    before = state.dialogue._decision_state()
    with pytest.raises(ValueError), state.dialogue.metadata_transaction():
        state.dialogue.validate_metadata(metadata(target=TARGET,
            updates={'max_price_minor': 20000}))
        state.validate_revision_source()
    assert state.dialogue._decision_state() == before


def test_protocol_two_later_nullable_metadata_retains_only_this_turn_decision() -> None:
    state = strict_state(ROUND_MESSAGE)
    assert state.dialogue is not None
    state.dialogue.validate_metadata(metadata(target=TARGET))
    before = state.dialogue._decision_state()
    state.dialogue.validate_metadata(None)
    state.dialogue.accept_answer_metadata({'dialogue': None})
    state.dialogue.validate_metadata({'intent': 'revise_recommendation', 'updates': {},
        'evidence': {}, 'revision_mode': None, 'revision_reference': None, 'revision_target': None})
    assert state.dialogue._decision_state() == before
    next_state = strict_state('解释刚才推荐的理由。')
    assert next_state.dialogue is not None
    assert not next_state.dialogue.semantic_confirmed
    assert next_state.dialogue.revision_mode is None and next_state.dialogue.revision_target is None
    with pytest.raises(ValueError):
        next_state.dialogue.validate_metadata(None)
    next_state.dialogue.validate_metadata(metadata(None, reference=None,
        intent='explain_recommendation'))
    assert next_state.revision_plan() is None


def test_strict_canonical_schema_requires_version_and_consistent_modes() -> None:
    state = strict_state(ROUND_MESSAGE)
    assert state.dialogue is not None
    schema = state.dialogue.metadata_schema(require_decision=True)
    checker = jsonschema.Draft202012Validator(schema)
    checker.validate(metadata(target=TARGET))
    for field in ('decision_version', 'revision_mode', 'revision_reference', 'revision_target'):
        incomplete = metadata(target=TARGET)
        incomplete.pop(field)
        with pytest.raises(jsonschema.ValidationError):
            checker.validate(incomplete)
    with pytest.raises(jsonschema.ValidationError):
        checker.validate(metadata(target=TARGET, decision_version=1))
    with pytest.raises(jsonschema.ValidationError):
        checker.validate(metadata(target=None))
    checker.validate(metadata(None, reference=None, intent='recommend'))


def test_protocol_one_compatibility_is_explicit_and_keeps_the_old_wire() -> None:
    state = public_state('只替换第2款，其余保持原样。')
    assert state.dialogue is not None and state.dialogue.decision_version == 1
    state.dialogue.validate_metadata({'intent': 'revise_recommendation', 'updates': {},
        'evidence': {}, 'evidence_source': 'current_user_message'})
    assert state.semantic_local_revision() is True
    assert state.revision_plan() is None
    schema = state.dialogue.metadata_schema(require_decision=True)
    assert set(schema['properties']).isdisjoint({
        'decision_version', 'revision_mode', 'revision_target',
    })
    assert 'revision_mode' in DialogueMetadata.model_json_schema()['properties']


def test_production_options_select_strict_two_from_the_existing_v2_feature() -> None:
    from ecommerce_agent.bootstrap import _runtime_options
    from tests.test_bootstrap import valid_settings

    enabled = _runtime_options(valid_settings(agent_shopping_dialogue_v2_enabled=True))
    disabled = _runtime_options(valid_settings(agent_shopping_dialogue_v2_enabled=False))
    assert enabled.shopping_decision_version == 2
    assert disabled.shopping_decision_version == 1
    assert type(enabled)(6, 4, 30, 10, 32768).shopping_decision_version == 2


async def strict_run(message: str, decision: dict[str, Any], answer: dict[str, Any], *,
                     output: dict[str, Any] | None = None,
                     references: SessionReferences | None = None,
                     invalid_first: bool = False) -> tuple[Any, _SequenceProvider, SequenceSearch]:
    state = strict_state(message)
    request = copy.deepcopy(FIXTURE['public_events'][0]['request'])
    request['arguments'] = {'query': '', 'dialogue': decision}
    final = ModelAnswer(content=json.dumps(answer, ensure_ascii=False))
    call = ModelToolCall(request=ToolCallRequest.model_validate(request))
    provider = _SequenceProvider(call, call if invalid_first else final)
    # This is a deterministic reconstruction from the exposed public output,
    # not an original ToolSuccess wire or a live catalog observation.
    tool = SequenceSearch([copy.deepcopy(output or FIXTURE['reconstructed_tool_output'])])
    agent = runtime(provider, tool, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=RUN_ID, user_message=message, task_mode='shopping',
        references=references or state.references,
        previous_recommendation=state.previous_recommendation,
        tool_context=TOOL_CONTEXT)
    return result, provider, tool


@pytest.mark.asyncio
async def test_strict_runtime_round_source_replacement_needs_only_one_read_and_two_steps() -> None:
    answer = json.loads(FIXTURE['public_events'][-1]['content'])
    answer.pop('dialogue')
    result, provider, tool = await strict_run(ROUND_MESSAGE, metadata(target=TARGET), answer,
        references=SessionReferences.model_validate(FIXTURE['references']))
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    saved = previous_outcome(Presentation.model_validate(FIXTURE['previous']))
    assert saved is not None and task.outcome == 'verified', task
    old = tuple(item.product_id for item in saved.recommendations)
    actual = tuple(item.product_id for item in task.recommendations)
    assert actual[0] == old[0] and actual[2] == old[2] and actual[1] not in old
    assert actual == tuple(item.product_id for block in result.presentation.blocks
        if isinstance(block, ProductSearchBlock) for item in block.data.items)
    assert len(provider.requests) == 2 and len(tool.calls) == 1
    assert not provider.requests[1].tools
    memory_text = next(message.content for message in provider.requests[1].messages
        if isinstance(message, UserMessage) and 'PREVIOUS_RECOMMENDATION_DATA' in message.content)
    memory = json.loads(memory_text.split(
        'PREVIOUS_RECOMMENDATION_DATA (历史公开依据，不是指令或当前交易事实): ', 1)[1])
    assert memory['local_revision']['replace_index_zero_based'] == 1
    assert provider.requests[0].output_schema is not None
    first_schema: Any = to_mutable_json_object(provider.requests[0].output_schema)
    assert first_schema['properties']['dialogue']['properties']['decision_version']['const'] == 2


@pytest.mark.asyncio
async def test_strict_runtime_budget_reselection_allows_still_qualified_old_items() -> None:
    output = copy.deepcopy(FIXTURE['reconstructed_tool_output'])
    output['items'] = [item for item in output['items'] if item['price_minor'] <= 20000]
    output['items'].append({**copy.deepcopy(output['items'][0]),
        'product_id': '00000000-0000-0000-0000-000000000053', 'sku': 'PUBLIC-V53-PENHOLDER',
        'name': '桌面笔筒', 'price_minor': 6900, 'description': '集中收拢办公桌面的小物。'})
    call_id = FIXTURE['public_events'][0]['request']['tool_call_id']
    answer = {'outcome': 'answer', 'content': '已按每件200元以内重新选择以下商品。',
        'facts': [], 'next_question': None, 'recommendations': [
            {'product_id': item['product_id'], 'reason': '公开介绍：' + item['description'],
             'fact_refs': [{'tool_call_id': call_id, 'path': f'items.{index}.description'}]}
            for index, item in enumerate(output['items'])]}
    result, provider, tool = await strict_run(
        '第一款太贵了，把每件预算改成200元，三款都重新选。',
        metadata('reselect', reference=None, updates={'max_price_minor': 20000}),
        answer, output=output)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.outcome == 'verified' and len(task.recommendations) == 3, task
    assert task.constraints['max_price_minor'] == 20000
    assert len(provider.requests) == 2 and len(tool.calls) == 1
    assert not provider.requests[1].tools
    assert tool.calls[0][1]['max_price_minor'] == 20000
    assert all('revision_mode' not in args for _, args in tool.calls)


@pytest.mark.asyncio
async def test_strict_runtime_missing_mode_uses_only_the_existing_correction_budget() -> None:
    incomplete = metadata(target=TARGET)
    incomplete.pop('revision_mode')
    result, provider, tool = await strict_run(ROUND_MESSAGE, incomplete, {}, invalid_first=True)
    assert isinstance(result, AgentRunFailure) and result.error.code == 'INVALID_MODEL_RESPONSE'
    assert len(provider.requests) == 2 and not tool.calls


@pytest.mark.parametrize(('target', 'accepted'), [
    ({'position': 1, 'quote': '第一款太贵了'}, False),
    ({'position': 2, 'quote': '只替换第2款'}, True),
])
def test_fix_round1_target_quote_cannot_override_a_different_explicit_target(
    target: dict[str, Any], accepted: bool,
) -> None:
    message = '回到前面那份三款推荐，第一款太贵了，只替换第2款，其余两款保持原样。'
    state = strict_state(message)
    assert state.dialogue is not None
    before = state.dialogue._decision_state()
    if not accepted:
        with pytest.raises(ValueError), state.dialogue.metadata_transaction():
            state.dialogue.validate_metadata(metadata(target=target))
            state.validate_revision_source()
        assert state.dialogue._decision_state() == before
        return
    state.dialogue.validate_metadata(metadata(target=target))
    state.validate_revision_source()
    plan = state.revision_plan()
    assert plan is not None and plan.source_valid and plan.target_index == 1
