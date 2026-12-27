"""Frozen V47 headphone replies: selected pairs can prove typed numeric differences."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelResponse, ModelToolCall
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.commerce.shopping import ProductFilter
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolDefinition,
    ToolSuccess,
    to_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import TOOL_CONTEXT, runtime

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v47_public_headphone_delta.json')
                    .read_text(encoding='utf-8'))
SOURCE = UUID(FIXTURE['source_run_id'])
EVENTS = FIXTURE['public_events']
CALL_ID = EVENTS[0]['request']['tool_call_id']
OUTPUT = FIXTURE['observations_reconstructed'][0]['output']
IDS = tuple(UUID(item['product_id']) for item in OUTPUT['items'])
DELTA = '比前一款重55克。'


def _answer(attempt: int = -1) -> dict[str, Any]:
    payload = cast(dict[str, Any], json.loads(EVENTS[attempt]['content']))
    # The runtime consumes dialogue before passing the envelope to the verifier.
    payload.pop('dialogue', None)
    return payload


def _observations(output: dict[str, Any] | None = None) -> tuple[ToolSuccess, ...]:
    return (ToolSuccess.model_validate({
        'tool_call_id': CALL_ID, 'tool_name': 'search_products_filtered',
        'output': copy.deepcopy(OUTPUT if output is None else output),
    }),)


def _verify(
    payload: dict[str, Any] | None = None, *, output: dict[str, Any] | None = None,
    observations: tuple[ToolSuccess, ...] | None = None,
    constraints: dict[str, JsonValue] | None = None,
) -> tuple[str, TaskOutcomeBlock]:
    payload = _answer() if payload is None else payload
    return verify_shopping_answer(
        json.dumps(payload, ensure_ascii=False),
        _observations(output) if observations is None else observations,
        intent='recommend',
        constraints=FIXTURE['constraints'] if constraints is None else constraints,
        user_message=FIXTURE['message'], requested_count=len(payload['recommendations']),
        run_id=SOURCE,
    )


def _pair_reason(reason: str, *, index: int = 1) -> dict[str, Any]:
    payload = _answer()
    payload['content'] = '以下商品可供参考。'
    for item in payload['recommendations']:
        item['reason'] = ('公开规格为头戴式。'
                          if item['product_id'] == str(IDS[0]) else '支持主动降噪。')
    payload['recommendations'][index]['reason'] = reason
    return payload


def _assert_native(text: str, task: TaskOutcome, proposed: dict[str, Any]) -> None:
    assert task.outcome == 'verified', task.issues
    if proposed['content'] == _answer()['content']:
        # The frozen opening makes a catalog-wide assertion. Keep the existing
        # summary replacement while retaining every checked native choice/reason.
        assert task.answer_origin == 'fallback'
        assert task.issues == (
            '未采用模型开场中的无依据声明；已保留核对通过的商品、顺序和逐件理由。',
        )
        assert proposed['content'] not in text
    else:
        assert task.answer_origin == 'grounded' and not task.issues, task.issues
    assert tuple(r.product_id for r in task.recommendations) == IDS
    assert [r.reason for r in task.recommendations] == [
        r['reason'] for r in proposed['recommendations']]
    assert all(item['reason'] in text for item in proposed['recommendations'])
    assert task.recommendation_source_run_id == SOURCE
    assert task.free_text_support == 'unverified'


def test_frozen_cards_and_same_id_catalog_supply_actual_two_weights_and_scalar_refs() -> None:
    cards = FIXTURE['actual_tool_presentation']['blocks'][0]['data']['items']
    assert [item['product_id'] for item in cards] == [str(identity) for identity in IDS]
    assert [item['specifications']['weight_g'] for item in cards] == [210, 265]
    assert cards[1]['specifications']['weight_g'] - cards[0]['specifications']['weight_g'] == 55
    assert sum(len(r['fact_refs']) for r in _answer()['recommendations']) == 11
    for index, item in enumerate(OUTPUT['items']):
        assert item['description'] == FIXTURE['same_id_catalog'][item['product_id']]['description']
        assert item['specifications'] == cards[index]['specifications']
    for recommendation in _answer()['recommendations']:
        for ref in recommendation['fact_refs']:
            value = OUTPUT
            for segment in ref['path'].split('.'):
                value = value[int(segment)] if isinstance(value, list) else value[segment]
            assert value is not None and type(value) in {str, int, float, bool}


def test_actual_corrected_public_reply_keeps_both_native_reasons_and_correct_difference() -> None:
    proposed = _answer()
    text, block = _verify(proposed)
    _assert_native(text, block.data, proposed)
    assert DELTA in text


def test_actual_first_public_array_reference_still_requires_correction() -> None:
    _, block = _verify(_answer(1))
    assert block.data.outcome == 'unknown' and not block.data.recommendations
    assert any('use_cases' in issue and 'scalar' in issue for issue in block.data.issues)


@pytest.mark.parametrize(('index', 'reason'), [
    (1, '比前一款重55克。'),
    (0, '比后一款轻55克。'),
    (1, '比轻行头戴耳机（合成样品）重55克。'),
    (1, '续航比前一款长16小时。'),
    (1, '比前一款贵100元。'),
])
def test_selected_ordered_pair_proves_weight_battery_and_price_differences(
    index: int, reason: str,
) -> None:
    proposed = _pair_reason(reason, index=index)
    text, block = _verify(proposed)
    _assert_native(text, block.data, proposed)


@pytest.mark.parametrize('reason', [
    '比前一款重56克。',
    '比前一款轻55克。',
    '比前一款重55千克。',
    '比前一款重55小时。',
    '续航比前一款长15小时。',
    '续航比前一款短16小时。',
    '比前一款便宜100元。',
    '比前一款贵100美元。',
    '比前一款重55克，支持防水。',
    '比前一款重55克，重量264克。',
])
def test_difference_cannot_exempt_wrong_math_direction_units_or_adjacent_claims(
    reason: str,
) -> None:
    _, block = _verify(_pair_reason(reason))
    assert block.data.outcome == 'unknown' and not block.data.recommendations
    assert block.data.answer_origin == 'fallback'


@pytest.mark.parametrize('reason', [
    '比前一款重55克，前一款重量265克。',
    '比前一款重55克，轻行头戴耳机（合成样品）重量265克。',
])
def test_verified_delta_does_not_exempt_another_product_absolute_weight(reason: str) -> None:
    _, block = _verify(_pair_reason(reason))
    assert block.data.outcome == 'unknown' and not block.data.recommendations
    assert block.data.answer_origin == 'fallback'


def test_difference_cannot_refer_to_an_observed_but_unselected_product() -> None:
    output = copy.deepcopy(OUTPUT)
    unselected = copy.deepcopy(output['items'][0])
    unselected.update(product_id='00000000-0000-0000-0000-000000009999', name='未选耳机')
    output['items'].append(unselected)
    _, block = _verify(_pair_reason('比未选耳机重55克。'), output=output)
    assert block.data.outcome == 'unknown' and not block.data.recommendations


def test_difference_cannot_refer_to_a_removed_previous_choice() -> None:
    payload = _pair_reason('比前一款重55克。')
    payload['recommendations'] = payload['recommendations'][1:]
    _, block = _verify(payload)
    assert block.data.outcome == 'unknown' and not block.data.recommendations


@pytest.mark.parametrize('index', [0, 1])
def test_physical_difference_requires_published_sources_for_both_products(index: int) -> None:
    output = copy.deepcopy(OUTPUT)
    output['items'][index]['specifications']['source'] = None
    _, block = _verify(_pair_reason('比前一款重55克。'), output=output)
    assert block.data.outcome == 'unknown' and not block.data.recommendations


@pytest.mark.parametrize('value', ['210', True, None])
def test_physical_difference_requires_correct_typed_numeric_operands(value: object) -> None:
    output = copy.deepcopy(OUTPUT)
    output['items'][0]['specifications']['weight_g'] = value
    _, block = _verify(_pair_reason('比前一款重55克。'), output=output)
    assert block.data.outcome == 'unknown' and not block.data.recommendations


def test_price_difference_requires_the_same_currency_for_both_operands() -> None:
    output = copy.deepcopy(OUTPUT)
    output['items'][0]['currency'] = 'USD'
    _, block = _verify(_pair_reason('比前一款贵100元。'), output=output, constraints={})
    assert block.data.outcome == 'unknown' and not block.data.recommendations


def test_pair_support_does_not_allow_model_cross_product_fact_references() -> None:
    payload = _answer()
    payload['recommendations'][1]['fact_refs'].append({
        'tool_call_id': CALL_ID, 'path': 'items.0.specifications.weight_g',
    })
    _, block = _verify(payload)
    assert block.data.outcome == 'unknown' and not block.data.recommendations
    assert any('Reference belongs to another product' in issue for issue in block.data.issues)


def test_server_saves_both_latest_weight_facts_without_cross_product_model_refs() -> None:
    old = copy.deepcopy(OUTPUT)
    for item, weight in zip(old['items'], (200, 250), strict=True):
        item['specifications']['weight_g'] = weight
    older = ToolSuccess(tool_call_id='older-search', tool_name='search_products_filtered',
                        output=to_json_object(old))
    payload = _pair_reason('比前一款重55克。')
    payload['recommendations'][0]['fact_refs'] = [{
        'tool_call_id': CALL_ID, 'path': 'items.0.specifications.wearing_style',
    }]
    text, block = _verify(payload, observations=(older, *_observations()))
    _assert_native(text, block.data, payload)
    weights = [fact for fact in block.data.facts if fact.path.endswith('.weight_g')]
    assert {(fact.product_id, fact.value, fact.tool_call_id) for fact in weights} == {
        (IDS[0], 210, CALL_ID), (IDS[1], 265, CALL_ID),
    }
    assert all(type(fact.value) is int and fact.subject and fact.display_value for fact in weights)
    assert all(ref.path != 'items.0.specifications.weight_g'
               for ref in block.data.recommendations[1].fact_refs)


def test_stale_pair_difference_is_rejected_even_when_an_older_observation_proves_it() -> None:
    old = copy.deepcopy(OUTPUT)
    old['items'][0]['specifications']['weight_g'] = 215
    older = ToolSuccess(tool_call_id='older-search', tool_name='search_products_filtered',
                        output=to_json_object(old))
    _, block = _verify(_pair_reason('比前一款重50克。'), observations=(older, *_observations()))
    assert block.data.outcome == 'unknown' and not block.data.recommendations


def test_historical_explanation_verifies_original_correct_delta_from_saved_task_facts() -> None:
    _, previous = _verify()
    assert previous.data.outcome == 'verified', previous.data.issues
    payload = _answer()
    payload['content'] = '以下说明上次两款的取舍。'
    text, explained = verify_shopping_answer(
        json.dumps(payload, ensure_ascii=False), (), intent='explain_recommendation',
        constraints=FIXTURE['constraints'], user_message='为什么推荐这两款？',
        previous=Presentation(blocks=(previous,)), structured_explanation_requested=True,
        user_history=(FIXTURE['message'],),
    )
    _assert_native(text, explained.data, payload)
    assert explained.data.intent == 'explain_recommendation' and not explained.data.issues
    assert explained.data.facts == previous.data.facts


class Search(StubTool):
    @property
    def definition(self) -> ToolDefinition:
        return super().definition.model_copy(update={
            'read_only': True,
            'input_schema': to_json_object(ProductFilter.model_json_schema()),
        })


async def _run(
    responses: list[ModelResponse], *, previous: Presentation | None = None,
    message: str | None = None,
) -> tuple[AgentRunSuccess, ScriptedModelProvider, Search]:
    provider = ScriptedModelProvider(responses)
    search = Search('search_products_filtered', output=copy.deepcopy(OUTPUT))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             run_timeout_seconds=10, model_timeout_seconds=2,
                             max_answer_bytes=32768)
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(2, 65536))
    result = await agent.run(run_id=SOURCE, user_message=message or FIXTURE['message'],
                             task_mode='shopping', tool_context=TOOL_CONTEXT,
                             previous_recommendation=previous)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    return result, provider, search


def _task(result: AgentRunSuccess) -> TaskOutcome:
    assert result.presentation is not None
    return next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))


@pytest.mark.asyncio
async def test_actual_first_answer_and_repair_use_one_correction_three_steps_one_read() -> None:
    result, provider, search = await _run([
        ModelToolCall(request=ToolCallRequest.model_validate(EVENTS[0]['request'])),
        ModelAnswer(content=EVENTS[1]['content']), ModelAnswer(content=EVENTS[2]['content']),
    ])
    assert result.model_steps == len(provider.requests) == 3
    assert result.tool_calls == len(search.calls) == 1 and provider.remaining == 0
    assert not provider.requests[-1].tools
    assert ProductFilter.model_validate(search.calls[0][1]) == ProductFilter.model_validate({
        **FIXTURE['constraints'], 'query': '耳机', 'query_terms': ['耳机', '头戴式耳机'],
        'limit': 20,
    })
    assert 'dialogue' not in search.calls[0][1] and 'requested_count' not in search.calls[0][1]
    _assert_native(result.answer, _task(result), _answer())
    assert result.presentation is not None
    assert tuple(item.product_id for block in result.presentation.blocks
                 if isinstance(block, ProductSearchBlock) for item in block.data.items) == IDS
    assert {(fact.product_id, fact.value) for fact in _task(result).facts
            if fact.path.endswith('.weight_g')} == {(IDS[0], 210), (IDS[1], 265)}


@pytest.mark.asyncio
async def test_runtime_explains_saved_native_delta_without_new_read_or_correction() -> None:
    _, previous = _verify()
    assert previous.data.outcome == 'verified', previous.data.issues
    payload = _answer()
    payload['content'] = '以下说明上次两款的取舍。'
    payload['dialogue'] = {'intent': 'explain_recommendation', 'updates': {}, 'evidence': {},
                           'evidence_source': 'current_user_message'}
    result, provider, search = await _run([
        ModelAnswer(content=json.dumps(payload, ensure_ascii=False)),
    ], previous=Presentation(blocks=(previous,)), message='为什么推荐这两款？')
    assert result.model_steps == len(provider.requests) == 1 and provider.remaining == 0
    assert result.tool_calls == 0 and not search.calls
    _assert_native(result.answer, _task(result), payload)
    assert _task(result).facts == previous.data.facts and not _task(result).issues


@pytest.mark.asyncio
async def test_spent_correction_then_wrong_delta_is_unknown_without_another_call() -> None:
    wrong = _answer()
    wrong['recommendations'][1]['reason'] = wrong['recommendations'][1]['reason'].replace(
        '重55克', '重56克')
    result, provider, search = await _run([
        ModelToolCall(request=ToolCallRequest.model_validate(EVENTS[0]['request'])),
        ModelAnswer(content=EVENTS[1]['content']),
        ModelAnswer(content=json.dumps(wrong, ensure_ascii=False)),
    ])
    assert result.model_steps == len(provider.requests) == 3
    assert result.tool_calls == len(search.calls) == 1 and provider.remaining == 0
    task = _task(result)
    assert task.outcome == 'unknown' and task.answer_origin == 'fallback'
    assert not task.recommendations and task.recommendation_source_run_id is None
    assert result.presentation is not None
    assert all(not isinstance(block, ProductSearchBlock) for block in result.presentation.blocks)
