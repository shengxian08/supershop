"""Controlled canonical-2 decisions over public facts, never new live-model evidence.

The observations below are deterministic reconstructions of the exposed V51
fixture, with one explicitly synthetic penholder for the generic budget probe.
They are not original ToolSuccess wires or unseen acceptance examples.
"""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ModelAnswer,
    ModelToolCall,
    SystemMessage,
)
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.agent.runtime.shopping_repair import _safe_metadata
from ecommerce_agent.presentation.models import (
    Presentation,
    ProductComparisonBlock,
    ProductDetailBlock,
    ProductSearchBlock,
)
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.recommendation_memory import recover_recommendation
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object
from tests.agent.runtime.test_format_regeneration_runtime import _format_error, _SequenceProvider
from tests.agent.runtime.test_historical_revision_source_v52 import FIXTURE
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_revision_decision_v53 import metadata
from tests.agent.runtime.test_runtime import TOOL_CONTEXT, options, runtime

PUBLIC_ROWS: list[dict[str, Any]] = copy.deepcopy(FIXTURE['reconstructed_tool_output']['items'])
LIGHT, TRAVEL, KEYBOARD, LAMP, TOTE = PUBLIC_ROWS
PENHOLDER = {**copy.deepcopy(LAMP),
    'product_id': '00000000-0000-0000-0000-000000000053', 'sku': 'PUBLIC-V53-PENHOLDER',
    'name': '桌面笔筒', 'price_minor': 6900, 'description': '集中收拢办公桌面的小物。'}


def canonical(intent: str, *, mode: str | None = None, **changes: Any) -> dict[str, Any]:
    return metadata(mode, intent=intent, reference=None, **changes)


def chosen(rows: list[dict[str, Any]], call_id: str, *, office: bool = False,
           source_rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    source = source_rows or rows
    recommendations = []
    for row in rows:
        index = next(i for i, value in enumerate(source)
                     if value['product_id'] == row['product_id'])
        path = f'items.{index}.description'
        reason = '公开介绍：' + row['description']
        if office:
            if row['product_id'] in (LIGHT['product_id'], TRAVEL['product_id']):
                reason = '若你办公时听内容，可参考这款；公开适用场景包含办公。'
                path = f'items.{index}.specifications.use_cases.1'
            elif row['product_id'] == KEYBOARD['product_id']:
                reason = '若你在桌面打字，公开介绍明确面向桌面工作与书写，可作为办公候选。'
            elif row['product_id'] == LAMP['product_id']:
                reason = '若你办公时阅读，公开介绍为柔和光线陪伴阅读。'
            elif row['product_id'] == TOTE['product_id']:
                reason = '若你办公时需要收拢零散小物，公开介绍为装下随身小物的帆布包。'
        recommendations.append({'product_id': row['product_id'], 'reason': reason,
            'fact_refs': [{'tool_call_id': call_id, 'path': path}]})
    return {'outcome': 'answer', 'content': '以下依据公开资料给出参考。',
            'facts': [], 'recommendations': recommendations, 'next_question': None}


class OfflineDialogue:
    """The real runtime and reference projection, with only in-process fake tools."""

    def __init__(self, *, public_saved: bool = False) -> None:
        self.refs = (SessionReferences.model_validate(FIXTURE['references']) if public_saved
                     else SessionReferences(selected_task='shopping'))
        self.saved = (Presentation.model_validate(FIXTURE['previous']) if public_saved else None)
        self.index = 0
        self.results: list[AgentRunSuccess] = []
        self.providers: list[_SequenceProvider] = []
        self.reads: list[StubTool] = []
        self.write = StubTool('propose_cart_change')

    def call_id(self) -> str:
        return f'public-v53-{self.index + 1}'

    async def turn(self, message: str, decision: dict[str, Any], answer: dict[str, Any], *,
                   tool_name: str | None = 'search_products_filtered',
                   rows: list[dict[str, Any]] | None = None,
                   arguments: dict[str, Any] | None = None,
                   prefix_error: ModelProviderError | None = None) -> AgentRunSuccess:
        self.index += 1
        call_id = f'public-v53-{self.index}'
        output: Any = (
            (rows or [])[0] if tool_name == 'get_product_detail'
            else {'items': rows or [], 'has_more': False,
                  'observed_at': PUBLIC_ROWS[0]['observed_at']})
        tool = StubTool(tool_name or 'search_products_filtered', output=output)
        response = ModelAnswer(content=json.dumps(answer, ensure_ascii=False))
        responses: list[Any] = []
        if prefix_error is not None:
            responses.append(prefix_error)
        if tool_name is None:
            response = ModelAnswer(content=json.dumps({**answer, 'dialogue': decision},
                                                       ensure_ascii=False))
        else:
            args = (arguments if arguments is not None else {'query': ''})
            responses.append(ModelToolCall(request=ToolCallRequest(tool_call_id=call_id,
                name=tool_name, arguments=to_json_object({**args, 'dialogue': decision}))))
        responses.extend([response, response])  # An unexpected correction is an assertion failure.
        provider = _SequenceProvider(*responses)
        agent = runtime(provider, tool, self.write, runtime_options=replace(options(),
            shopping_dialogue_v2_enabled=True, shopping_decision_version=2,
            max_answer_bytes=32768, run_timeout_seconds=5, model_timeout_seconds=2))
        result = await agent.run(run_id=UUID(int=53000 + self.index), user_message=message,
            task_mode='shopping', references=self.refs, previous_recommendation=self.saved,
            reasoning_effort='high', tool_context=TOOL_CONTEXT)
        assert isinstance(result, AgentRunSuccess), result
        assert result.presentation is not None
        expected_steps = (1 if tool_name in (None, 'get_product_detail') else 2)
        expected_steps += prefix_error is not None
        assert len(provider.requests) == expected_steps, task_of(result).issues
        assert len(tool.calls) == (0 if tool_name is None else 1)
        assert all(request.reasoning_effort == 'high' for request in provider.requests)
        assert not self.write.calls
        self.refs = project_references(self.refs, result.presentation)
        task = previous_outcome(result.presentation)
        assert task is not None
        if task.intent in {'recommend', 'revise_recommendation'} and task.recommendations:
            assert task.outcome == 'verified'
            recovered = recover_recommendation(result.presentation, result.answer,
                                               UUID(int=53000 + self.index))
            assert recovered is not None
            self.saved = recovered
        self.results.append(result)
        self.providers.append(provider)
        self.reads.append(tool)
        return result


def task_of(result: AgentRunSuccess) -> TaskOutcome:
    assert result.presentation is not None
    return next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))


def ids(task: TaskOutcome) -> tuple[str, ...]:
    return tuple(str(item.product_id) for item in task.recommendations)


def explanation(saved: Presentation | None) -> dict[str, Any]:
    task = previous_outcome(saved)
    assert task is not None
    return {'outcome': 'answer', 'content': '以下按这份推荐的顺序解释依据。', 'facts': [],
        'recommendations': [item.model_dump(mode='json') for item in task.recommendations],
        'next_question': None}


@pytest.mark.asyncio
async def test_strict_two_eight_turns_office_why_compare_select_return_replace_why() -> None:
    dialogue = OfflineDialogue()
    initial = [LIGHT, LAMP, TOTE]
    answer = chosen(initial, dialogue.call_id(), source_rows=PUBLIC_ROWS)
    answer['content'] = '还不清楚你的用途和预算，先给出初步参考。'
    first = await dialogue.turn('先推荐些东西，用途和预算还没想好。', canonical('recommend'),
                                answer, rows=PUBLIC_ROWS)
    assert len(task_of(first).recommendations) == 3
    office = [KEYBOARD, LAMP, LIGHT]
    second = await dialogue.turn('主要用于办公，按这个用途重新选三款。',
        canonical('revise_recommendation', mode='reselect',
                  updates={'preferred_use_case': 'office', 'requested_count': 3}),
        chosen(office, dialogue.call_id(), office=True, source_rows=PUBLIC_ROWS), rows=PUBLIC_ROWS)
    office_ids = ids(task_of(second))
    assert office_ids != ids(task_of(first))
    assert task_of(second).constraints['use_case'] == 'office'
    why = await dialogue.turn('为什么给我推荐这三款？', canonical('explain_recommendation'),
        explanation(dialogue.saved), tool_name=None)
    assert ids(task_of(why)) == office_ids
    assert why.presentation is not None
    assert not any(isinstance(block, ProductSearchBlock) for block in why.presentation.blocks)
    compared = [LIGHT, KEYBOARD]
    compare_call = dialogue.call_id()
    comparison_facts = [
        {'tool_call_id': compare_call, 'path': f'items.{index}.{field}', 'value': row[field]}
        for index, row in enumerate(compared)
        for field in ('name', 'description', 'price_minor', 'currency')
    ]
    comparison_facts.append({'tool_call_id': compare_call,
        'path': 'items.0.specifications.use_cases.1', 'value': 'office'})
    comparison = {'outcome': 'answer', 'content': '比较说明', 'facts': comparison_facts,
        'comparison': {'groups': [{'tool_call_id': compare_call,
            'items': chosen(compared, compare_call, office=True)['recommendations'],
            'differences': [{'field': 'price_minor', 'left_product_id': LIGHT['product_id'],
                             'right_product_id': KEYBOARD['product_id']}]}]}}
    comparison_result = await dialogue.turn('把刚才第3款和第1款按这个顺序比较。',
        canonical('compare'), comparison, tool_name='compare_products', rows=compared,
        arguments={'product_ids': [KEYBOARD['product_id'], LIGHT['product_id']]})
    assert comparison_result.presentation is not None
    assert task_of(comparison_result).outcome == 'verified', task_of(comparison_result).issues
    comparison_card = next(block for block in comparison_result.presentation.blocks
                           if isinstance(block, ProductComparisonBlock))
    assert tuple(str(item.product_id) for item in comparison_card.data.items) == (
        LIGHT['product_id'], KEYBOARD['product_id'])
    detail = await dialogue.turn('我选刚才比较的第2款，先查看详情。',
        canonical('product_detail', selection='select'),
        {'outcome': 'answer', 'content': '已查看公开详情。', 'facts': []},
        tool_name='get_product_detail', rows=[KEYBOARD],
        arguments={'product_id': TOTE['product_id']})
    assert dialogue.reads[-1].calls[0][1]['product_id'] == KEYBOARD['product_id']
    assert task_of(detail).selected_product_id == UUID(KEYBOARD['product_id'])
    revised = [KEYBOARD, TRAVEL, LIGHT]
    sixth = await dialogue.turn('回到第2轮的三款办公推荐，只替换第2款，其余两款保持原样。',
        canonical('revise_recommendation', mode='replace_one',
            revision_reference='saved_recommendation',
            target={'position': 2, 'quote': '只替换第2款'}),
        chosen(revised, dialogue.call_id(), office=True, source_rows=PUBLIC_ROWS), rows=PUBLIC_ROWS)
    revised_ids = ids(task_of(sixth))
    assert revised_ids[0] == office_ids[0] and revised_ids[2] == office_ids[2]
    assert revised_ids[1] not in office_ids
    seventh = await dialogue.turn('解释刚刚换好这份清单的理由。',
        canonical('explain_recommendation'), explanation(dialogue.saved), tool_name=None)
    assert ids(task_of(seventh)) == revised_ids
    assert seventh.presentation is not None
    assert not any(isinstance(block, (
        ProductSearchBlock, ProductComparisonBlock, ProductDetailBlock,
    )) for block in seventh.presentation.blocks)
    last = await dialogue.turn('整份清单改成两款，办公用途继续。',
        canonical('revise_recommendation', mode='reselect', updates={'requested_count': 2}),
        chosen([KEYBOARD, LIGHT], dialogue.call_id(), office=True, source_rows=PUBLIC_ROWS),
        rows=PUBLIC_ROWS)
    assert len(task_of(last).recommendations) == 2
    assert task_of(last).requested_recommendation_count == 2
    assert len(dialogue.results) == 8 and sum(len(tool.calls) for tool in dialogue.reads) == 6
    for result in dialogue.results:
        assert result.presentation is not None
        wire = result.presentation.model_dump_json()
        assert '"decision_version"' not in wire and '"revision_mode"' not in wire
        assert Presentation.model_validate_json(wire) == result.presentation


@pytest.mark.asyncio
async def test_strict_two_retains_purpose_across_budget_exclusion_and_count_changes() -> None:
    dialogue = OfflineDialogue(public_saved=True)
    catalog = [*PUBLIC_ROWS, PENHOLDER]
    changes: list[tuple[str, dict[str, Any], list[dict[str, Any]], str, object]] = [
        ('每件预算降到200元，整组三款重新选。',
         {'updates': {'max_price_minor': 20000}}, [LAMP, TOTE, PENHOLDER],
         'max_price_minor', 20000),
        ('每件预算提高到400元，重新选这组。',
         {'updates': {'max_price_minor': 40000}}, [KEYBOARD, LAMP, TOTE],
         'max_price_minor', 40000),
        ('取消每件预算上限，重新选。', {'updates': {'max_price_minor': None}},
         [KEYBOARD, LAMP, TOTE], 'max_price_minor', None),
        ('再排除台灯，重新选三款。', {'updates': {'exclude_terms': ['台灯']}},
         [KEYBOARD, LIGHT, TOTE], 'exclude_terms', ['香氛', '靠枕', '台灯']),
        ('解除对台灯的排除，其他排除继续，整组重新选。',
         {'remove_items': {'exclude_terms': ['台灯']}}, [KEYBOARD, LAMP, TOTE],
         'exclude_terms', ['香氛', '靠枕']),
        ('整份清单只要两款，重新选择。', {'updates': {'requested_count': 2}},
         [KEYBOARD, LAMP], 'requested_count', 2),
        ('整份清单恢复默认数量，重新选择。', {'count_mode': 'default'},
         [KEYBOARD, LAMP, TOTE], 'count_mode', 'default'),
        ('数量不限，整组重新选择。', {'count_mode': 'unlimited'},
         [LAMP, TOTE], 'count_mode', 'unlimited'),
        ('取消所有商品排除项，数量仍不限，整组重新选。',
         {'updates': {'exclude_terms': None}}, [KEYBOARD, LAMP], 'exclude_terms', None),
    ]
    for message, delta, selection, key, expected in changes:
        result = await dialogue.turn(message, canonical('revise_recommendation', mode='reselect',
            **delta), chosen(selection, dialogue.call_id(), office=True, source_rows=catalog),
            rows=catalog)
        task = task_of(result)
        assert task.constraints['use_case'] == 'office'
        assert task.preference_fields == ('use_case',)
        assert ids(task) == tuple(item['product_id'] for item in selection)
        arguments = dialogue.reads[-1].calls[0][1]
        assert arguments['preferred_use_case'] == 'office'
        if key == 'requested_count':
            assert task.requested_recommendation_count == expected
            assert key not in arguments
        elif key == 'count_mode':
            assert task.recommendation_count_mode == expected
        else:
            assert task.constraints.get(key) == expected
            if expected is None:
                assert key not in arguments
            else:
                value = arguments[key]
                actual = list(value) if isinstance(value, tuple) else value
                assert actual == expected
        assert not dialogue.write.calls


@pytest.mark.asyncio
async def test_strict_two_replace_all_excludes_every_old_identity_and_explains_shortage() -> None:
    dialogue = OfflineDialogue(public_saved=True)
    old = previous_outcome(dialogue.saved)
    assert old is not None
    new_rows = [LIGHT, TRAVEL]
    result = await dialogue.turn('回到之前的三款推荐，三款全换，不要保留旧商品。',
        canonical('revise_recommendation', mode='replace_all',
                  revision_reference='saved_recommendation'),
        chosen(new_rows, dialogue.call_id(), office=True, source_rows=PUBLIC_ROWS),
        rows=PUBLIC_ROWS)
    task = task_of(result)
    assert task.outcome == 'verified' and len(task.recommendations) == 2
    assert not set(ids(task)) & {str(item.product_id) for item in old.recommendations}
    assert '不足' in result.answer or '少于' in result.answer
    assert task.constraints == old.constraints


@pytest.mark.asyncio
async def test_strict_two_recovery_keeps_protocol_and_only_one_shared_correction() -> None:
    dialogue = OfflineDialogue(public_saved=True)
    rows = [KEYBOARD, LAMP, TOTE]
    result = await dialogue.turn('每件预算改成500元，重新选择三款。',
        canonical('revise_recommendation', mode='reselect', updates={'max_price_minor': 50000}),
        chosen(rows, dialogue.call_id(), office=True, source_rows=PUBLIC_ROWS), rows=PUBLIC_ROWS,
        prefix_error=_format_error())
    assert task_of(result).constraints['max_price_minor'] == 50000
    provider = dialogue.providers[-1]
    assert len(provider.requests) == 3 and len(dialogue.reads[-1].calls) == 1
    repair_system = provider.requests[1].messages[0]
    assert isinstance(repair_system, SystemMessage)
    assert 'decision_version' in repair_system.content and 'revision_mode' in repair_system.content
    assert '"const": 2' in repair_system.content


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', [
    'missing_version', 'wrong_amount', 'wrong_target_quote', 'wrong_current_display_source',
])
async def test_strict_two_runtime_rejects_unbound_decisions_before_any_read_or_write(
    invalid: str,
) -> None:
    decision = metadata(target={'position': 2, 'quote': '只替换第2款'})
    message = '只替换第2款，其余保持原样。'
    if invalid == 'missing_version':
        decision.pop('decision_version')
    elif invalid == 'wrong_amount':
        message = '预算改成200元，整组重新选择。'
        decision = canonical('revise_recommendation', mode='reselect',
                             updates={'max_price_minor': 30000})
    elif invalid == 'wrong_target_quote':
        decision['revision_target']['quote'] = '当前用户没说过的目标'
    else:
        message = '回到前面那份三款办公推荐，只替换第2款，其余保持原样。'
        decision['revision_reference'] = 'current_display'
    output: Any = {'items': PUBLIC_ROWS, 'has_more': False}
    tool = StubTool('search_products_filtered', output=output)
    write = StubTool('propose_cart_change')
    call = ModelToolCall(request=ToolCallRequest(tool_call_id='invalid-v53',
        name=tool.definition.name,
        arguments=to_json_object({'query': '', 'dialogue': decision})))
    provider = _SequenceProvider(call, call)
    agent = runtime(provider, tool, write, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=UUID(int=53500), user_message=message, task_mode='shopping',
        references=SessionReferences.model_validate(FIXTURE['references']),
        previous_recommendation=Presentation.model_validate(FIXTURE['previous']),
        tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunFailure) and result.error.code == 'INVALID_MODEL_RESPONSE'
    assert len(provider.requests) == 2 and not tool.calls and not write.calls


def test_correction_guidance_never_preserves_an_unbound_target_quote_as_current_evidence() -> None:
    rejected = metadata(target={'position': 2, 'quote': 'UNBOUND_TARGET_QUOTE_V53'})
    safe = _safe_metadata(rejected, '只替换第2款。')
    assert 'UNBOUND_TARGET_QUOTE_V53' not in json.dumps(safe)


def test_strict_two_context_exposes_only_the_checked_current_turn_revision_plan() -> None:
    from ecommerce_agent.agent.models.contracts import UserMessage
    from ecommerce_agent.agent.runtime.context import ContextBuilder
    from tests.agent.runtime.test_revision_decision_v53 import strict_state

    state = strict_state('只替换第2款，其余保持原样。')
    assert state.dialogue is not None
    state.dialogue.validate_metadata(metadata(target={'position': 2, 'quote': '只替换第2款'}))
    state.validate_revision_source()
    request = ContextBuilder().build(state, ())
    system_message = request.messages[0]
    assert isinstance(system_message, SystemMessage)
    system = system_message.content
    data = json.loads(system.split('CURRENT_DIALOGUE_DATA: ', 1)[1].split('\n', 1)[0])
    assert data['decision_version'] == 2 and data['revision_mode'] == 'replace_one'
    assert data['revision_target']['position'] == 2
    assert 'revision_target.quote' in system
    assert any(isinstance(message, UserMessage) for message in request.messages)
    assert not any(isinstance(message, AssistantMessage) for message in request.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [
    'wrong_position', 'keep_old_target', 'stale_reference', 'invented_price',
    'invented_inventory', 'invented_inventory_with_caveat',
    'contradict_known_spec', 'replace_all_keeps_old_ids',
])
async def test_strict_two_final_guards_keep_id_money_stock_spec_and_citation_checks(
    fault: str,
) -> None:
    answer = json.loads(FIXTURE['public_events'][-1]['content'])
    answer.pop('dialogue')
    decision = metadata(target={'position': 2, 'quote': '只替换第2款'})
    message = '回到前面三款办公推荐，只替换第2款，其余保持原样。'
    if fault == 'wrong_position':
        answer['recommendations'][0], answer['recommendations'][1] = (
            answer['recommendations'][1], answer['recommendations'][0])
    elif fault == 'keep_old_target':
        answer = chosen([KEYBOARD, LAMP, TOTE],
            FIXTURE['public_events'][0]['request']['tool_call_id'], office=True,
            source_rows=PUBLIC_ROWS)
    elif fault == 'stale_reference':
        answer['recommendations'][1]['fact_refs'][0]['tool_call_id'] = 'historical-not-current'
    elif fault == 'invented_price':
        answer['recommendations'][1]['reason'] = '这款耳机售价399元，公开用途包含办公。'
    elif fault == 'invented_inventory':
        answer['recommendations'][1]['reason'] = '这款耳机现货999件，公开用途包含办公。'
    elif fault == 'invented_inventory_with_caveat':
        answer['recommendations'][1]['reason'] = '这款耳机现货999件而佩戴舒适度未知。'
    elif fault == 'contradict_known_spec':
        answer['recommendations'][1]['reason'] = '这款耳机支持主动降噪，公开用途包含办公。'
    else:
        message = '回到前面三款办公推荐，三款全部换掉。'
        decision = canonical('revise_recommendation', mode='replace_all',
                             revision_reference='saved_recommendation')
    call = copy.deepcopy(FIXTURE['public_events'][0]['request'])
    call['arguments'] = {'query': '', 'dialogue': decision}
    call = ModelToolCall(request=ToolCallRequest.model_validate(call))
    response = ModelAnswer(content=json.dumps(answer, ensure_ascii=False))
    provider = _SequenceProvider(call, response, response)
    tool = StubTool('search_products_filtered', output=copy.deepcopy(
        FIXTURE['reconstructed_tool_output']))
    write = StubTool('propose_cart_change')
    agent = runtime(provider, tool, write, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=UUID(int=53600), user_message=message, task_mode='shopping',
        references=SessionReferences.model_validate(FIXTURE['references']),
        previous_recommendation=Presentation.model_validate(FIXTURE['previous']),
        tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    task = task_of(result)
    assert task.outcome == 'unknown' and not task.recommendations, task
    assert len(provider.requests) == 3 and len(tool.calls) == 1 and not write.calls
    # replace_all has only two new qualified candidates for a target of three,
    # so its first synthesis may still offer reads. Correction always closes reads.
    start = 2 if fault == 'replace_all_keeps_old_ids' else 1
    assert all(not request.tools for request in provider.requests[start:])
    assert result.presentation is not None
    assert not any(isinstance(block, ProductSearchBlock) for block in result.presentation.blocks)


@pytest.mark.asyncio
async def test_strict_two_after_a_metadata_correction_keeps_nullable_final_scope_without_more_calls(
) -> None:
    valid = copy.deepcopy(FIXTURE['public_events'][0]['request'])
    valid['arguments'] = {'query': '', 'dialogue': metadata(
        target={'position': 2, 'quote': '只替换第2款'})}
    invalid = copy.deepcopy(valid)
    invalid['arguments']['dialogue'].pop('revision_mode')
    answer = json.loads(FIXTURE['public_events'][-1]['content'])
    answer['dialogue'] = None
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(invalid)),
        ModelToolCall(request=ToolCallRequest.model_validate(valid)),
        ModelAnswer(content=json.dumps(answer, ensure_ascii=False)),
    )
    tool = StubTool('search_products_filtered', output=copy.deepcopy(
        FIXTURE['reconstructed_tool_output']))
    agent = runtime(provider, tool, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=UUID(int=53700),
        user_message='回到前面三款办公推荐，只替换第2款，其余保持原样。', task_mode='shopping',
        references=SessionReferences.model_validate(FIXTURE['references']),
        previous_recommendation=Presentation.model_validate(FIXTURE['previous']),
        tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert task_of(result).outcome == 'verified'
    assert len(provider.requests) == 3 and len(tool.calls) == 1
    repair_system = provider.requests[1].messages[0]
    assert isinstance(repair_system, SystemMessage)
    assert '"const": 2' in repair_system.content


@pytest.mark.asyncio
async def test_strict_contract_survives_the_legacy_conversation_option() -> None:
    tool = StubTool('search_products_filtered', output=copy.deepcopy(
        FIXTURE['reconstructed_tool_output']))
    call = ModelToolCall(request=ToolCallRequest(tool_call_id='missing-contract',
        name='search_products_filtered', arguments=to_json_object({'query': ''})))
    provider = _SequenceProvider(call, call)
    agent = runtime(provider, tool, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2,
        conversation_enabled=False, max_answer_bytes=32768))
    result = await agent.run(run_id=UUID(int=53800), user_message='推荐三款办公商品。',
        task_mode='shopping', tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunFailure) and result.error.code == 'INVALID_MODEL_RESPONSE'
    assert len(provider.requests) == 2 and not tool.calls
    schema: Any = provider.requests[0].output_schema
    assert schema is not None and 'dialogue' in schema['required']


async def _fix_round1_replace(
    dialogue: OfflineDialogue, message: str, target: dict[str, Any],
    selection: list[dict[str, Any]], *, reference: str, office: bool,
) -> tuple[Any, _SequenceProvider, StubTool, StubTool]:
    """Controlled strict-2 follow-up, with the existing single correction available."""
    call_id = 'v53-fix-round1-replacement'
    call = ModelToolCall(request=ToolCallRequest(tool_call_id=call_id,
        name='search_products_filtered', arguments=to_json_object({'query': '',
            'dialogue': canonical('revise_recommendation', mode='replace_one',
                revision_reference=reference, target=target)})))
    answer = ModelAnswer(content=json.dumps(chosen(selection, call_id, office=office,
        source_rows=PUBLIC_ROWS), ensure_ascii=False))
    provider = _SequenceProvider(call, answer, answer)
    read = StubTool('search_products_filtered', output=copy.deepcopy(
        FIXTURE['reconstructed_tool_output']))
    write = StubTool('propose_cart_change')
    agent = runtime(provider, read, write, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2,
        max_answer_bytes=32768))
    result = await agent.run(run_id=UUID(int=53902), user_message=message, task_mode='shopping',
        references=dialogue.refs, previous_recommendation=dialogue.saved, tool_context=TOOL_CONTEXT)
    return result, provider, read, write


@pytest.mark.asyncio
@pytest.mark.parametrize('correct_target', [False, True])
async def test_fix_round1_runtime_motive_and_requested_target_are_consistent(
    correct_target: bool,
) -> None:
    dialogue = OfflineDialogue(public_saved=True)
    message = '回到前面那份三款推荐，第一款太贵了，只替换第2款，其余两款保持原样。'
    target = ({'position': 2, 'quote': '只替换第2款'} if correct_target
              else {'position': 1, 'quote': '第一款太贵了'})
    selection = ([KEYBOARD, TRAVEL, TOTE] if correct_target else [LIGHT, LAMP, TOTE])
    result, provider, read, write = await _fix_round1_replace(
        dialogue, message, target, selection, reference='saved_recommendation', office=True)
    assert not write.calls
    assert len(provider.requests) == 2
    if not correct_target:
        assert isinstance(result, AgentRunFailure)
        assert result.error.code == 'INVALID_MODEL_RESPONSE'
        assert not read.calls
        return
    assert isinstance(result, AgentRunSuccess), result
    task = task_of(result)
    assert task.outcome == 'verified' and not task.issues
    assert ids(task) == tuple(row['product_id'] for row in selection)
    assert len(read.calls) == 1 and not provider.requests[1].tools
    assert result.presentation is not None
    assert tuple(str(item.product_id) for block in result.presentation.blocks
        if isinstance(block, ProductSearchBlock) for item in block.data.items) == ids(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(('message', 'append_third'), [
    ('在这整份清单中只替换第2款。', True),
    ('在这整份清单中只替换第2款。', False),
    ('只替换第2款。', False),
])
async def test_fix_round1_single_replacement_preserves_a_real_verified_shortage(
    message: str, append_third: bool,
) -> None:
    dialogue = OfflineDialogue()
    initial_rows = [LIGHT, TRAVEL]
    initial = await dialogue.turn('用途还没确定，先推荐一些商品。', canonical('recommend'),
        chosen(initial_rows, dialogue.call_id()), rows=initial_rows)
    old = task_of(initial)
    assert old.outcome == 'verified' and len(old.recommendations) == 2
    assert old.recommendation_count_mode == 'default'
    assert old.requested_recommendation_count is None
    assert '少于默认3款' in initial.answer
    assert dialogue.saved is not None and previous_outcome(dialogue.saved) is not None
    assert dialogue.refs.recommendation_source_run_id == old.recommendation_source_run_id
    assert tuple(str(identity) for identity in dialogue.refs.candidate_product_ids) == ids(old)
    selection = [LIGHT, LAMP, TOTE] if append_third else [LIGHT, LAMP]
    result, provider, read, write = await _fix_round1_replace(dialogue, message,
        {'position': 2, 'quote': '只替换第2款'}, selection,
        reference='current_display', office=False)
    assert isinstance(result, AgentRunSuccess), result
    task = task_of(result)
    assert len(read.calls) == 1 and not write.calls
    assert task.recommendation_count_mode == 'default'
    assert task.requested_recommendation_count is None
    assert all(not request.tools for request in provider.requests[1:])
    if append_third:
        assert task.outcome == 'unknown' and not task.recommendations, task
        assert any('原清单2款' in issue for issue in task.issues)
        assert len(provider.requests) == 3
        assert result.presentation is not None
        assert not any(isinstance(block, ProductSearchBlock)
                       for block in result.presentation.blocks)
        return
    assert task.outcome == 'verified' and not task.issues, task
    assert ids(task) == (LIGHT['product_id'], LAMP['product_id'])
    assert len(task.recommendations) == len(old.recommendations) == 2
    assert len(provider.requests) == 2
    assert result.presentation is not None
    assert tuple(str(item.product_id) for block in result.presentation.blocks
        if isinstance(block, ProductSearchBlock) for item in block.data.items) == ids(task)
