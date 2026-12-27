# ruff: noqa: RUF001
"""Public V33 delivery regressions; no held-out scenarios or real model calls."""
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_reason_claims_v14 import _verify

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v33_public_recommendation_failures.json')
                    .read_text(encoding='utf-8'))
BUDGET_MESSAGE = '预算改成每件200元以内，仍然要三款'


def budget_answer(*, corrected: bool = False) -> str:
    value = copy.deepcopy(FIXTURE['budget']['model_json'])
    if corrected:
        value['recommendations'][2] = {
            'product_id': FIXTURE['budget']['items'][3]['product_id'],
            'reason': '如果办公桌需要归拢随身小物，可以考虑这款；'
                      '公开介绍写明装下随身小物的帆布包，容量尚未提供。',
            'fact_refs': [{'tool_call_id': 'search', 'path': 'items.3.description'}],
        }
    return json.dumps(value, ensure_ascii=False)


def test_exact_public_noise_reason_never_becomes_a_dangling_contradiction() -> None:
    content = FIXTURE['noise']['model_json']
    value = json.loads(content)
    call = value['recommendations'][0]['fact_refs'][0]['tool_call_id']
    observed = ToolSuccess(tool_call_id=call, tool_name='search_products_filtered',
        output=to_json_object({'items': FIXTURE['noise']['items'], 'has_more': False}))
    text, block = verify_shopping_answer(content, (observed,), intent='recommend', constraints={},
        requested_count=2, user_message='推荐两款头戴式耳机，每款400元以内，不接受入耳式')
    assert block.data.outcome == 'verified'
    reason = block.data.recommendations[0].reason
    assert reason.startswith(value['recommendations'][0]['reason'].split('；')[0] + '；')
    assert '不支持降噪' in reason
    assert '降噪为支持' not in text
    assert '降噪是否支持' not in text
    assert any(ref.path == 'items.0.specifications.noise_cancelling'
               for ref in block.data.recommendations[0].fact_refs)


@pytest.mark.parametrize('noise', [False, True])
@pytest.mark.parametrize('reason', [
    '降噪未标注为支持。', '降噪功能未标注为否。',
    '未标注降噪是否支持。', '未提供是否支持主动降噪。',
    '降噪未知；佩戴感受资料尚未提供。',
])
def test_known_boolean_absence_correction_consumes_the_complete_proposition(
    noise: bool, reason: str,
) -> None:
    text, data = _verify(reason, name='轻行耳机', description='公开演示规格。',
                        specifications={'source': 'published', 'noise_cancelling': noise})
    assert data.outcome == 'verified'
    label = '支持降噪' if noise else '不支持降噪'
    assert label in text
    assert '降噪为支持' not in text and '降噪为否' not in text
    assert '降噪是否支持' not in text
    if '佩戴感受' in reason:
        assert '佩戴感受资料尚未提供' in text


@pytest.mark.parametrize('noise', [False, True])
@pytest.mark.parametrize('reason', [
    '不支持降噪为支持。', '支持降噪为不支持。',
    '不带主动降噪功能为true。', '支持主动降噪规格是false。',
])
def test_conflicting_prefix_and_suffix_boolean_claims_are_rejected(
    noise: bool, reason: str,
) -> None:
    _, data = _verify(reason, name='轻行耳机', description='公开演示规格。',
                      specifications={'source': 'published', 'noise_cancelling': noise})
    assert data.outcome == 'unknown' and data.issues and not data.recommendations


@pytest.mark.parametrize('source', [None, 'published'])
def test_unknown_boolean_is_not_converted_to_a_supported_fact(source: str | None) -> None:
    reason = '降噪未标注为支持。'
    text, data = _verify(reason, name='轻行耳机', description='公开演示规格。',
                        specifications={'source': source, 'noise_cancelling': None})
    assert data.outcome == 'verified' and reason in text
    assert data.recommendations[0].reason == reason


@pytest.mark.parametrize('message', [BUDGET_MESSAGE, '不要通勤用品，仍然只用于办公'])
def test_budget_change_cannot_authorize_an_unrequested_positive_purpose(message: str) -> None:
    observed = ToolSuccess(tool_call_id='search', tool_name='search_products_filtered',
        output=to_json_object({'items': FIXTURE['budget']['items'], 'has_more': False}))
    _, block = verify_shopping_answer(budget_answer(), (observed,),
        intent='revise_recommendation', constraints={'use_case': 'office',
            'currency': 'CNY', 'max_price_minor': 20000},
        preference_fields=('use_case',), requested_count=3, user_message=message)
    assert block.data.outcome == 'unknown' and block.data.issues
    assert not block.data.recommendations


@pytest.mark.parametrize('scenario', ['conditional_office', 'explicit_commute', 'no_purpose'])
def test_purpose_guard_keeps_soft_inference_explicit_new_needs_and_generic_browsing(
    scenario: str,
) -> None:
    observed = ToolSuccess(tool_call_id='search', tool_name='search_products_filtered',
        output=to_json_object({'items': FIXTURE['budget']['items'], 'has_more': False}))
    constraints: dict[str, Any] = {'currency': 'CNY', 'max_price_minor': 20000}
    if scenario != 'no_purpose':
        constraints['use_case'] = 'office'
    message = ('还要兼顾通勤听音，预算每件200元以内，仍然要三款'
               if scenario == 'explicit_commute' else BUDGET_MESSAGE)
    content = budget_answer(corrected=scenario == 'conditional_office')
    _, block = verify_shopping_answer(content, (observed,), intent='revise_recommendation',
        constraints=constraints, preference_fields=('use_case',), requested_count=3,
        user_message=message)
    assert block.data.outcome == 'verified' and not block.data.issues
    assert [str(item.product_id) for item in block.data.recommendations] == [
        item['product_id'] for item in json.loads(content)['recommendations']]
    assert [item.reason for item in block.data.recommendations] == [
        item['reason'] for item in json.loads(content)['recommendations']]


@pytest.mark.parametrize('absence', [
    '未说明是否适合办公', '办公适用性未知', '尚不确定是否用于办公',
    '办公用途尚未明确', '未说明能否用于办公', '办公适合程度尚不确定',
])
def test_unknown_purpose_propositions_cannot_justify_a_different_purpose(absence: str) -> None:
    value = json.loads(budget_answer())
    value['recommendations'][2]['reason'] = value['recommendations'][2]['reason'].replace(
        '未标注办公用途', absence,
    )
    observed = ToolSuccess(tool_call_id='search', tool_name='search_products_filtered',
        output=to_json_object({'items': FIXTURE['budget']['items'], 'has_more': False}))
    _, block = verify_shopping_answer(json.dumps(value, ensure_ascii=False), (observed,),
        intent='revise_recommendation', constraints={'use_case': 'office',
            'currency': 'CNY', 'max_price_minor': 20000},
        preference_fields=('use_case',), requested_count=3, user_message=BUDGET_MESSAGE)
    assert block.data.outcome == 'unknown' and block.data.issues
    assert not block.data.recommendations


@pytest.mark.asyncio
async def test_runtime_uses_one_repair_for_drift_and_keeps_model_reselection_order() -> None:
    tool = StubTool('search_products_filtered', output={
        'items': copy.deepcopy(FIXTURE['budget']['items']), 'has_more': False,
    })
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest(tool_call_id='search', name=tool.definition.name,
            arguments=to_json_object({'query': '', 'limit': 20, 'dialogue': {
                'intent': 'revise_recommendation',
                'updates': {'max_price_minor': 20000, 'requested_count': 3},
                'evidence': {'max_price_minor': BUDGET_MESSAGE, 'requested_count': '仍然要三款'},
                'evidence_source': 'current_user_message',
            }}))),
        ModelAnswer(content=budget_answer()),
        ModelAnswer(content=budget_answer(corrected=True)),
    ])
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message=BUDGET_MESSAGE, task_mode='shopping',
        tool_context=TOOL_CONTEXT, references=SessionReferences(selected_task='shopping',
            selected_constraints={'use_case': 'office', 'currency': 'CNY',
                                  'max_price_minor': 50000}, preference_fields=('use_case',)))
    assert isinstance(result, AgentRunSuccess), result
    assert result.model_steps == 3 and result.tool_calls == 1 and len(tool.calls) == 1
    assert len(provider.requests) == 3
    assert provider.requests[1].tools == provider.requests[2].tools == ()
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    cards = next(block.data.items for block in result.presentation.blocks
                 if isinstance(block, ProductSearchBlock))
    expected = [item['product_id']
                for item in json.loads(budget_answer(corrected=True))['recommendations']]
    assert not task.issues and [str(item.product_id) for item in task.recommendations] == expected
    assert [str(item.product_id) for item in cards] == expected
    assert task.constraints['max_price_minor'] == 20000 and task.constraints['use_case'] == 'office'
