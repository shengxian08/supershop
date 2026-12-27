"""Captured V60 public text with DERIVED query/state controls; no provider replay."""

# ruff: noqa: RUF001
import copy
import json
from pathlib import Path
from typing import Any, NoReturn, cast
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.connection_evidence import connection_state
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.shopping_answers import _unsupported_text, previous_outcome
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object
from ecommerce_agent.tools.executor import ToolExecutor
from tests.agent.runtime.test_explanation_arrangement_v55 import (
    ITEMS,
    choices,
)
from tests.agent.runtime.test_explanation_arrangement_v55 import (
    previous as office_previous,
)
from tests.agent.runtime.test_runtime import TOOL_CONTEXT
from tests.agent.runtime.test_verified_retention_v59 import OfflineExecutor

F = json.loads((Path(__file__).parent / 'fixtures/v61_connection_recorded.json').read_bytes())
T2 = json.loads(F['t2_answer'])
T3 = json.loads(F['t3_corrected_answer'])
HEADSET = {**F['derived_tool_output']['items'][0], **{
    'specifications.' + key: value
    for key, value in F['derived_tool_output']['items'][0]['specifications'].items()
}}
PRIOR = Presentation.model_validate(F['t1_prior'])
UNSAFE_PRIOR = Presentation.model_validate(F['t2_unsafe_prior'])


@pytest.fixture(autouse=True)
def no_real_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError('V61 offline controls prohibit real transport/processes')

    monkeypatch.setattr('httpx.Client.send', blocked)
    monkeypatch.setattr('httpx.AsyncClient.send', blocked)
    monkeypatch.setattr('urllib.request.urlopen', blocked)
    monkeypatch.setattr('subprocess.Popen.__init__', blocked)


def task_of(result: AgentRunSuccess) -> TaskOutcome:
    task = previous_outcome(result.presentation)
    assert task is not None
    return task


async def recommend(
    first: str = F['t2_answer'], final: str | None = F['t2_answer'],
    *, output: dict[str, Any] | None = None, request: dict[str, Any] | None = None,
) -> tuple[AgentRunSuccess, ScriptedModelProvider, OfflineExecutor]:
    frames: list[ModelAnswer | ModelToolCall] = [
        ModelToolCall(request=ToolCallRequest.model_validate(request or F['t2_request'])),
        ModelAnswer(content=first),
    ]
    if final is not None:
        frames.append(ModelAnswer(content=final))
    provider = ScriptedModelProvider(frames)
    executor = OfflineExecutor(copy.deepcopy(
        F['derived_tool_output'] if output is None else output))
    agent = AgentRuntime(model_provider=provider,
        context_builder=ContextBuilder('Use only supplied tools.'),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(6, 5, 10, 2, 20000,
            shopping_dialogue_v2_enabled=True, shopping_decision_version=2))
    result = await agent.run(run_id=UUID(F['t2_run_id']), user_message=F['t2_message'],
        task_mode='shopping', reasoning_effort='high', tool_context=TOOL_CONTEXT,
        previous_recommendation=PRIOR,
        references=project_references(SessionReferences(selected_task='shopping'), PRIOR))
    assert isinstance(result, AgentRunSuccess), result
    return result, provider, executor


@pytest.mark.parametrize('frame', [T2, T3])
def test_captured_cable_free_suitability_requires_connection_evidence(
    frame: dict[str, Any],
) -> None:
    assert _unsupported_text(frame['recommendations'][1]['reason'], [HEADSET], {})


@pytest.mark.asyncio
async def test_repeat_bad_reason_spends_one_correction_then_keeps_verified_latest_choices() -> None:
    result, provider, executor = await recommend()
    task = task_of(result)
    assert task.answer_origin == 'fallback', 'captured unsupported reason must not stay grounded'
    assert task.outcome == 'verified' and len(provider.requests) == result.model_steps == 3
    assert len(executor.calls) == result.tool_calls == 1
    assert [str(r.product_id) for r in task.recommendations] == [
        r['product_id'] for r in T2['recommendations']]
    assert task.recommendations[0].reason == T2['recommendations'][0]['reason']
    assert task.recommendations[2].reason == T2['recommendations'][2]['reason']
    assert '不想被线缆' not in result.answer and '连接' in result.answer
    assert '无法确认' in result.answer and '办公' in task.recommendations[1].reason
    assert '210' in task.recommendations[1].reason and '32' in task.recommendations[1].reason
    assert task.recommendation_source_run_id == UUID(F['t2_run_id'])
    assert result.presentation is not None
    assert [str(p.product_id) for b in result.presentation.blocks
            if isinstance(b, ProductSearchBlock) for p in b.data.items] == [
        str(r.product_id) for r in task.recommendations]
    assert all(request.reasoning_effort == 'high' for request in provider.requests)


@pytest.mark.asyncio
async def test_final_order_is_used_instead_of_discarded_draft_or_query_order() -> None:
    latest = copy.deepcopy(T2)
    # DERIVED correction chooses a different, sourced office headphone too.
    latest['recommendations'][1]['product_id'] = F['derived_tool_output']['items'][1]['product_id']
    for ref in latest['recommendations'][1]['fact_refs']:
        ref['path'] = ref['path'].replace('items.0.', 'items.1.')
    latest['recommendations'] = [latest['recommendations'][i] for i in (2, 1, 0)]
    result, provider, _ = await recommend(final=json.dumps(latest, ensure_ascii=False))
    task = task_of(result)
    assert task.outcome == 'verified' and task.answer_origin == 'fallback'
    assert len(provider.requests) == 3
    assert [str(r.product_id) for r in task.recommendations] == [
        r['product_id'] for r in latest['recommendations']]
    assert '265' in task.recommendations[1].reason and '48' in task.recommendations[1].reason


@pytest.mark.asyncio
async def test_why_does_not_replay_an_unsupported_saved_connection_reason() -> None:
    original = UNSAFE_PRIOR.model_dump(mode='json')
    provider = ScriptedModelProvider([
        ModelAnswer(content=F['t3_initial_answer']),
        ModelAnswer(content=F['t3_corrected_answer']),
    ])
    executor = OfflineExecutor({})
    agent = AgentRuntime(model_provider=provider,
        context_builder=ContextBuilder('Use only supplied tools.'),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(6, 5, 10, 2, 20000,
            shopping_dialogue_v2_enabled=True, shopping_decision_version=2))
    result = await agent.run(run_id=UUID(F['t3_run_id']), user_message=F['t3_message'],
        task_mode='shopping', reasoning_effort='high', tool_context=TOOL_CONTEXT,
        previous_recommendation=UNSAFE_PRIOR,
        references=project_references(SessionReferences(selected_task='shopping'), UNSAFE_PRIOR))
    assert isinstance(result, AgentRunSuccess), result
    task = task_of(result)
    assert task.answer_origin == 'fallback' and task.outcome == 'verified'
    assert len(provider.requests) == 2 and result.tool_calls == len(executor.calls) == 0
    assert '不想被线缆' not in result.answer
    assert '此前' in result.answer and '依据不足' in result.answer
    assert [str(r.product_id) for r in task.recommendations] == [
        r['product_id'] for r in T2['recommendations']]
    assert task.recommendation_source_run_id == UUID(F['t2_run_id'])
    assert task.recommendations[0].reason == T2['recommendations'][0]['reason']
    assert task.recommendations[2].reason == T2['recommendations'][2]['reason']
    assert result.presentation is not None
    assert [block.kind for block in result.presentation.blocks] == ['agent_task']
    assert UNSAFE_PRIOR.model_dump(mode='json') == original
    repaired_row = next(row for row in result.answer.split('\n\n')
                        if '**' + HEADSET['name'] + '**' in row)
    assert '本轮按上次保存资料核实：' in repaired_row
    assert '上次的理由是' not in repaired_row
    for index in (0, 2):
        assert '上次的理由是「' + T2['recommendations'][index]['reason'] + '」' in result.answer


@pytest.mark.asyncio
async def test_positive_same_product_bluetooth_evidence_preserves_natural_answer() -> None:
    output = copy.deepcopy(F['derived_tool_output'])
    output['items'][0]['description'] += '支持蓝牙音频连接。'
    result, provider, _ = await recommend(final=None, output=output)
    task = task_of(result)
    assert task.outcome == 'verified' and task.answer_origin == 'grounded'
    assert task.summary == T2['content']
    assert [r.reason for r in task.recommendations] == [r['reason'] for r in T2['recommendations']]
    assert len(provider.requests) == 2


@pytest.mark.parametrize(('text', 'unsupported'), [
    ('如果你不想被线缆限制，请先核对连接方式。', False),
    ('如果你不想被线缆限制，这款是否合适还不能确认。', False),
    ('如果你不想被线缆限制，不建议选择这款。', False),
    ('如果你不想被线缆限制，这款合适与否尚不清楚。', False),
    ('无法确认这款是否无需接线。', False),
    ('没有依据说这款无需接线。', False),
    ('这款无需接线的说法没有依据。', False),
    ('如果你不想被线缆限制，可考虑这款。', True),
    ('如果你不想被线缆束缚，这款很合适。', True),
    ('这款无需接线。', True),
    ('材质未知但这款无需接线。', True),
    ('如果你不想被线缆限制，不能确认这款很合适，但推荐这款。', True),
    ('如果你不想被线缆限制，这款很合适，颜色未知。', True),
])
def test_connection_need_and_epistemic_scope_are_predicate_local(
    text: str, unsupported: bool,
) -> None:
    assert _unsupported_text(text, [HEADSET], {}) is unsupported


@pytest.mark.parametrize(('description', 'unsupported'), [
    ('支持蓝牙音频连接。', False),
    ('支持Bluetooth连接。', False),
    ('支持无线音频连接。', False),
    ('支持无线输入连接。', True),
    ('支持无线充电。', True),
    ('不支持蓝牙连接。', True),
    ('蓝牙连接方式未知。', True),
    ('不确定是否支持无线音频连接。', True),
    ('需核对是否支持蓝牙连接。', True),
])
def test_positive_connection_evidence_is_distinct_from_charging_and_unknowns(
    description: str, unsupported: bool,
) -> None:
    assert _unsupported_text('这款无需接线。', [{**HEADSET, 'description': description}], {}) \
        is unsupported


def test_connection_evidence_cannot_be_borrowed_from_a_sibling_or_wireless_charger() -> None:
    sibling = {**HEADSET, 'product_id': 'e6100000-0000-4000-8000-000000000002',
               'name': '蓝牙输入键盘', 'description': '支持蓝牙输入连接。'}
    assert _unsupported_text('轻行头戴耳机无需接线。', [HEADSET, sibling], {})
    assert not _unsupported_text('蓝牙输入键盘无需接线。', [HEADSET, sibling], {})
    charger = F['derived_tool_output']['items'][2]
    assert not _unsupported_text('若你想让桌面少些线缆，可看这款；公开介绍是无线充电支架。',
                                 [charger], {})


@pytest.mark.parametrize(('text', 'unsupported'), [
    ('如果你不想被线缆束缚，这款可考虑。', True),
    ('如果你需要免接线，这款可以先考虑。', True),
    ('蓝牙输入键盘支持蓝牙，轻行头戴耳机无需接线。', True),
    ('蓝牙输入键盘支持蓝牙，它无需接线。', False),
    ('第一款蓝牙输入键盘无需接线。', True),
    ('第二款蓝牙输入键盘无需接线。', False),
    ('如果你需要免接线，可考虑蓝牙输入键盘。', False),
    ('轻行头戴耳机只是候选；如果需要免接线，可考虑蓝牙输入键盘。', False),
])
def test_connection_predicates_keep_pronoun_ordinal_and_choice_identity_scope(
    text: str, unsupported: bool,
) -> None:
    sibling = {**HEADSET, 'product_id': 'e6100000-0000-4000-8000-000000000002',
               'name': '蓝牙输入键盘', 'description': '支持蓝牙输入连接。'}
    assert _unsupported_text(text, [HEADSET, sibling], {}) is unsupported


@pytest.mark.parametrize(('text', 'description', 'unsupported'), [
    ('这款不支持蓝牙。', '不支持蓝牙连接。', False),
    ('这款支持蓝牙。', '不支持蓝牙连接。', True),
    ('这款无需接线。', '支持蓝牙连接，但仅支持有线听音。', True),
    ('这款无需接线。', '支持蓝牙音频连接，也支持有线连接。', False),
    ('若你需要无线音频连接，可考虑这款。', '支持无线音频连接。', False),
    ('若你需要无线音频，可考虑这款。', '支持无线音频连接。', False),
    ('蓝牙连接是否支持还未知。', '办公用途。', False),
    ('这款并非无需接线。', '支持蓝牙音频连接。', True),
    ('这款不是无需接线。', '仅支持有线连接。', False),
    ('这款并非不是无需接线。', '仅支持有线连接。', True),
])
def test_connection_positive_negative_and_unknown_states(
    text: str, description: str, unsupported: bool,
) -> None:
    assert _unsupported_text(text, [{**HEADSET, 'description': description}], {}) is unsupported


@pytest.mark.parametrize(('name', 'description', 'unsupported'), [
    ('演示耳机', '支持无线音频连接。', False),
    ('演示键盘', '支持无线输入连接。', False),
    ('演示耳机', '支持无线输入连接。', True),
    ('演示键盘', '支持无线音频连接。', True),
    ('演示耳机', '可搭配蓝牙键盘使用。', True),
    ('演示耳机', '配备蓝牙遥控器。', True),
    ('演示键盘', '可搭配蓝牙耳机使用。', True),
    ('蓝牙头戴耳机', '公开听音用途。', False),
])
def test_public_connection_evidence_belongs_to_this_products_operation(
    name: str, description: str, unsupported: bool,
) -> None:
    subject = {**HEADSET, 'name': name, 'description': description,
               'specifications.product_type': 'keyboard' if '键盘' in name else 'headphones'}
    assert _unsupported_text('这款无需接线。', [subject], {}) is unsupported


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [
    'unknown_id', 'duplicate_id', 'cross_ref', 'stale_claim', 'wrong_count', 'unavailable',
    'missing_price', 'missing_currency', 'missing_sku', 'negative_price', 'missing_spec_source',
    'no_office_purpose', 'no_cited_purpose', 'invalid_json',
])
async def test_terminal_fallback_cannot_weaken_complete_selection_validation(failure: str) -> None:
    latest, output = copy.deepcopy(T2), copy.deepcopy(F['derived_tool_output'])
    headset = latest['recommendations'][1]
    if failure == 'unknown_id':
        headset['product_id'] = 'e6100000-0000-4000-8000-000000000099'
    elif failure == 'duplicate_id':
        latest['recommendations'][2] = copy.deepcopy(headset)
    elif failure == 'cross_ref':
        headset['fact_refs'][0]['path'] = 'items.1.specifications.use_cases.1'
    elif failure == 'stale_claim':
        latest['facts'] = [{'tool_call_id': F['t2_request']['tool_call_id'],
                           'path': 'items.0.specifications.battery_hours', 'value': 31}]
    elif failure == 'wrong_count':
        latest['recommendations'].pop()
    elif failure == 'unavailable':
        output['items'][0]['available'] = 0
    elif failure == 'missing_price':
        output['items'][0].pop('price_minor')
    elif failure == 'missing_currency':
        output['items'][0].pop('currency')
    elif failure == 'missing_sku':
        output['items'][0].pop('sku')
    elif failure == 'negative_price':
        output['items'][0]['price_minor'] = -1
    elif failure == 'missing_spec_source':
        output['items'][0]['specifications']['source'] = None
    elif failure == 'no_office_purpose':
        output['items'][0]['specifications']['use_cases'] = ['commute', 'travel']
    elif failure == 'no_cited_purpose':
        latest['recommendations'][0]['fact_refs'][0]['path'] = 'items.3.price_minor'
    final = '{invalid' if failure == 'invalid_json' else json.dumps(latest, ensure_ascii=False)
    result, provider, executor = await recommend(final=final, output=output)
    task = task_of(result)
    assert len(provider.requests) == 3 and len(executor.calls) == 1
    assert task.outcome == 'unknown' and not task.recommendations, failure


@pytest.mark.asyncio
async def test_successful_single_model_correction_keeps_its_exact_natural_reasons() -> None:
    final = copy.deepcopy(T2)
    final['recommendations'][1]['reason'] = (
        '若办公时需要听音，可以先看这款；公开用途含办公，连接方式还未提供。')
    result, provider, _ = await recommend(final=json.dumps(final, ensure_ascii=False))
    task = task_of(result)
    assert task.outcome == 'verified' and task.answer_origin == 'grounded'
    assert len(provider.requests) == 3
    assert [r.reason for r in task.recommendations] == [
        r['reason'] for r in final['recommendations']]


@pytest.mark.asyncio
@pytest.mark.parametrize('condition', ['valid', 'wrong_position', 'over_budget'])
async def test_failure_fallback_still_obeys_bound_replacement_positions_and_price(
    condition: str,
) -> None:
    # Fully DERIVED control using the existing V55 office/replacement scenario.
    prior = office_previous()
    indices = (3, 0, 2) if condition == 'wrong_position' else (0, 3, 2)
    decision = {'decision_version': 2, 'intent': 'revise_recommendation', 'updates': {},
                'evidence': {}, 'evidence_source': 'current_user_message',
                'revision_mode': 'replace_one', 'revision_reference': 'saved_recommendation',
                'revision_target': {'position': 2, 'quote': '只替换第2款'}}
    request = ToolCallRequest(tool_call_id='v61-replace', name='search_products_filtered',
                              arguments=to_json_object({'query': '', 'dialogue': decision}))
    selections = choices(indices, 'v61-replace')
    selections[2]['reason'] = '如果你不想被线缆限制，可考虑这款；公开用途包含办公。'
    wire = json.dumps({'outcome': 'answer', 'content': '以下是核对后的清单。',
                       'recommendations': selections}, ensure_ascii=False)
    provider = ScriptedModelProvider([ModelToolCall(request=request),
                                     ModelAnswer(content=wire), ModelAnswer(content=wire)])
    output: dict[str, Any] = {'items': copy.deepcopy(ITEMS), 'has_more': False}
    if condition == 'over_budget':
        output['items'][3]['price_minor'] = 40001
    executor = OfflineExecutor(output)
    agent = AgentRuntime(model_provider=provider,
        context_builder=ContextBuilder('Use only supplied tools.'),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(6, 5, 10, 2, 20000,
            shopping_dialogue_v2_enabled=True, shopping_decision_version=2))
    result = await agent.run(run_id=UUID(F['t2_run_id']),
        user_message='回到原来三款推荐，只替换第2款，其余商品和位置保持原样。',
        task_mode='shopping', reasoning_effort='high', tool_context=TOOL_CONTEXT,
        previous_recommendation=prior,
        references=project_references(SessionReferences(selected_task='shopping'), prior))
    assert isinstance(result, AgentRunSuccess), result
    task = task_of(result)
    assert len(provider.requests) == 3 and result.tool_calls == len(executor.calls) == 1
    if condition == 'valid':
        assert task.outcome == 'verified' and task.answer_origin == 'fallback'
        assert [str(r.product_id) for r in task.recommendations] == [
            r['product_id'] for r in selections]
        assert task.recommendation_operation is not None
        assert task.recommendation_operation.target_position == 2
    else:
        assert task.outcome == 'unknown' and not task.recommendations


@pytest.mark.asyncio
async def test_why_missing_original_purpose_reference_refuses_unsafe_replay() -> None:
    old = previous_outcome(UNSAFE_PRIOR)
    assert old is not None
    headset = old.recommendations[1]
    updated = headset.model_copy(update={'fact_refs': tuple(
        ref for ref in headset.fact_refs if '.use_cases.' not in ref.path)})
    task = old.model_copy(update={'recommendations': (
        old.recommendations[0], updated, old.recommendations[2])})
    prior = UNSAFE_PRIOR.model_copy(update={'blocks': tuple(
        block.model_copy(update={'data': task}) if isinstance(block, TaskOutcomeBlock) else block
        for block in UNSAFE_PRIOR.blocks)})
    provider = ScriptedModelProvider([ModelAnswer(content=F['t3_corrected_answer'])
                                     for _ in range(2)])
    executor = OfflineExecutor({})
    agent = AgentRuntime(model_provider=provider,
        context_builder=ContextBuilder('Use only supplied tools.'),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(6, 5, 10, 2, 20000,
            shopping_dialogue_v2_enabled=True, shopping_decision_version=2))
    result = await agent.run(run_id=UUID(F['t3_run_id']), user_message=F['t3_message'],
        task_mode='shopping', reasoning_effort='high', tool_context=TOOL_CONTEXT,
        previous_recommendation=prior,
        references=project_references(SessionReferences(selected_task='shopping'), prior))
    assert isinstance(result, AgentRunSuccess), result
    assert task_of(result).outcome == 'unknown' and not task_of(result).recommendations
    assert '不想被线缆' not in result.answer
    assert len(provider.requests) == 2 and result.tool_calls == len(executor.calls) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(('description', 'state'), [
    ('无线音频连接方式尚未提供。', 0),
    ('蓝牙连接不支持。', 0),
    ('同系列的另一款耳机支持无线音频连接；本款连接方式未知。', 0),
    ('蓝牙音频连接未知。', 0),
    ('蓝牙音频连接支持。', 1),
    ('本款支持蓝牙音频连接；材质未知。', 1),
    ('另一款耳机支持无线音频连接；本款也支持无线音频连接。', 1),
    ('另一款耳机的无线音频连接未知；本款支持无线音频连接。', 1),
    ('同系列的另一款耳机支持无线音频连接。', 0),
])
async def test_round1_derived_predicate_state_and_product_subject(
    description: str, state: int,
) -> None:
    # DERIVED independent-review controls; captured provider strings stay unchanged.
    output = copy.deepcopy(F['derived_tool_output'])
    output['items'][0]['description'] = description
    result, provider, executor = await recommend(output=output)
    task = task_of(result)
    assert (connection_state(output['items'][0]), task.answer_origin, len(provider.requests)) == (
        state, 'grounded' if state == 1 else 'fallback', 2 if state == 1 else 3)
    assert len(executor.calls) == result.tool_calls == 1
    if state == 1:
        assert task.outcome == 'verified' and task.answer_origin == 'grounded'
        assert len(provider.requests) == result.model_steps == 2
        assert [item.reason for item in task.recommendations] == [
            item['reason'] for item in T2['recommendations']]
    else:
        assert len(provider.requests) == result.model_steps == 3
        assert task.answer_origin == 'fallback' and '不想被线缆' not in result.answer
        if state == 0:
            assert task.outcome == 'verified' and '无法确认免线缆' in result.answer
        else:
            assert task.outcome == 'unknown' and not task.recommendations


def test_round1_bluetooth_entails_wireless_but_wireless_does_not_prove_bluetooth() -> None:
    bluetooth = {**HEADSET, 'description': '支持蓝牙音频连接。'}
    wireless = {**HEADSET, 'description': '支持无线音频连接。'}
    assert connection_state(bluetooth, 'wireless') == 1
    assert not _unsupported_text('若需要无线音频连接，可考虑这款。', [bluetooth], {})
    assert connection_state(wireless, 'bluetooth') == 0
    assert _unsupported_text('若需要蓝牙音频连接，可考虑这款。', [wireless], {})


def test_round1_bluetooth_denial_is_specific_and_wired_only_conflict_remains_known() -> None:
    no_bluetooth = {**HEADSET, 'description': '蓝牙连接不支持。'}
    assert connection_state(no_bluetooth, 'bluetooth') == -1
    assert connection_state(no_bluetooth, 'wireless') == 0
    assert connection_state(no_bluetooth) == 0
    wired_only = {**HEADSET, 'description': '仅支持有线连接，必须接线。'}
    assert connection_state(wired_only) == -1
    assert _unsupported_text('这款无需接线。', [wired_only], {})


@pytest.mark.parametrize('absence', ['规格未提供', '参数未知'])
def test_round2_connection_specification_absence_keeps_its_own_predicate(absence: str) -> None:
    # DERIVED wording controls; no captured answer or hardening oracle is edited.
    text = '蓝牙' + absence + '。'
    assert not _unsupported_text(text, [HEADSET], {})
    unknown = {**HEADSET, 'description': text}
    assert connection_state(unknown, 'bluetooth') == 0
    assert _unsupported_text('这款支持蓝牙音频连接。', [unknown], {})


def test_round2_unrelated_parameters_cannot_hide_or_negate_a_connection_claim() -> None:
    text = '其他参数未知，但这款支持蓝牙音频连接。'
    assert _unsupported_text(text, [HEADSET], {})
    known = {**HEADSET, 'description': '支持蓝牙音频连接；其他参数未知。'}
    assert connection_state(known, 'bluetooth') == 1
    assert not _unsupported_text(text, [known], {})
