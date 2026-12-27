"""A public search→detail drift must not discard an already executed user goal."""
# ruff: noqa: RUF001
import copy
import json
from pathlib import Path
from typing import cast

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, SystemMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from tests.agent.runtime.test_comparison_answers_v23 import products
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_read_authority_v25 import kinds, read_decision, record_read
from tests.agent.runtime.test_runtime import RUN_ID
from tests.agent.runtime.test_runtime_semantic_v16 import metadata, run
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v35_public_intent_drift.json').read_text(
    encoding='utf-8'))


def executed_search() -> tuple[InteractionDecision, tuple[ToolSuccess, ...]]:
    decision = read_decision(FIXTURE['message'])
    decision.confirm_read_intent('recommend')
    query = decision.prepare(ToolCallRequest(
        tool_call_id='executed-search', name='search_products_filtered', arguments={}))
    observations = record_read(decision, query, {'items': [FIXTURE['product']], 'has_more': False})
    return decision, observations


@pytest.mark.parametrize('intent', ['product_detail', 'compare', 'quote', 'explain_recommendation'])
@pytest.mark.parametrize('advisory', [None, {}])
def test_omitted_or_empty_advisory_cannot_replace_an_executed_goal(
    intent: str, advisory: object,
) -> None:
    decision, observations = executed_search()
    before = decision.plan(RUN_ID, observations=observations)
    assert before is not None and [step.status for step in before.steps] == ['completed']
    with pytest.raises(ValueError, match='confirmed read plan'):
        decision.confirm_read_intent(intent, goals=advisory)
    assert decision.plan(RUN_ID, observations=observations) == before
    assert kinds(decision) == ['search']


def test_answer_scope_can_narrow_without_erasing_completed_read_provenance() -> None:
    decision, observations = executed_search()
    before = decision.plan(RUN_ID, observations=observations)
    assert before is not None
    decision.confirm_read_intent('recommend', answer_scope='constraints')
    narrowed = decision.plan(RUN_ID, observations=observations)
    assert narrowed is not None and narrowed.steps == before.steps
    decision.confirm_read_intent('recommend')
    resumed = decision.plan(RUN_ID, observations=observations)
    assert resumed is not None and resumed.steps == before.steps
    assert [step.status for step in resumed.steps] == ['completed']


def test_same_declared_search_kind_may_refine_intent_without_rebinding_calls() -> None:
    decision, observations = executed_search()
    before = decision.plan(RUN_ID, observations=observations)
    decision.confirm_read_intent('revise_recommendation')
    after = decision.plan(RUN_ID, observations=observations)
    assert before is not None and after is not None and before.steps == after.steps


def test_before_any_read_the_semantic_decision_can_still_be_refined() -> None:
    decision = read_decision('推荐前请先看看第二款详情')
    decision.confirm_read_intent('recommend')
    decision.confirm_read_intent('product_detail')
    assert kinds(decision) == ['product_detail']


def test_an_already_declared_compound_phase_keeps_its_original_object_and_call_binding() -> None:
    decision = read_decision('比较第一款和第二款，然后查看第三款详情')
    decision.confirm_read_intent('compare', goals={'goals': [
        {'kind': 'compare', 'evidence': '比较第一款和第二款'},
        {'kind': 'product_detail', 'evidence': '查看第三款详情'},
    ]})
    pair = decision.prepare(ToolCallRequest(
        tool_call_id='pair', name='compare_products', arguments={}))
    observations = record_read(decision, pair, {'items': products(), 'has_more': False})
    decision.confirm_read_intent('product_detail')
    detail = decision.prepare(ToolCallRequest(
        tool_call_id='third', name='get_product_detail', arguments={}))
    assert detail.arguments['product_id'] == str(IDS[2])
    plan = decision.plan(RUN_ID, observations=observations)
    assert plan is not None and [step.kind for step in plan.steps] == ['compare', 'product_detail']
    assert [step.status for step in plan.steps] == ['completed', 'pending']


@pytest.mark.asyncio
async def test_exact_public_drift_repairs_the_original_unknown_requirement_answer() -> None:
    product = copy.deepcopy(FIXTURE['product'])
    product['observed_at'] = product['catalog_evidence']['observed_at']
    for key in ('catalog_evidence', 'inventory_evidence'):
        product.pop(key)
    search = StubTool('search_products_filtered', output=cast(dict[str, ToolJsonValue], {
        'items': [product], 'has_more': False,
    }))
    detail = StubTool('get_product_detail', output=product)
    repaired: dict[str, object] = {
        'outcome': 'unknown',
        'content': '现有资料未提供防蓝光认证编号及100瓦USB-C输出依据，无法确认符合这两项要求。',
        'facts': [], 'recommendations': [], 'next_question': None,
        'dialogue': metadata('recommend', answer_scope='constraints'),
    }
    provider = ScriptedModelProvider([
        *(ModelToolCall(request=ToolCallRequest.model_validate(request))
          for request in FIXTURE['requests']),
        ModelAnswer(content=json.dumps(repaired, ensure_ascii=False)),
    ])
    result = await run(provider, search, detail, message=FIXTURE['message'],
                       references=SessionReferences(selected_task='shopping',
                                                     selected_constraints=FIXTURE['constraints']))
    assert isinstance(result, AgentRunSuccess), result
    assert result.model_steps == 3 and result.tool_calls == 1
    assert len(search.calls) == 1 and not detail.calls
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.intent == 'recommend' and task.outcome == 'unknown' and not task.recommendations
    assert '防蓝光认证编号' in result.answer and '100瓦USB-C输出' in result.answer
    assert '无法' in result.answer or '不能' in result.answer
    assert [block.kind for block in result.presentation.blocks] == ['agent_task']
    assert result.workflow is not None
    assert [step.kind for step in result.workflow.steps] == ['search']
    assert [step.status for step in result.workflow.steps] == ['completed']
    repair = provider.requests[-1]
    system = repair.messages[0]
    assert isinstance(system, SystemMessage)
    assert 'confirmed read plan' in system.content
    assert repair.output_format == 'json_object'
    data = json.loads(system.content.split('<REJECTED_SHOPPING_DATA>', 1)[1].split(
        '</REJECTED_SHOPPING_DATA>', 1)[0])
    assert data['kind'] == 'tool'
    assert data['request']['tool_call_id'] == FIXTURE['requests'][1]['tool_call_id']
    assert data['request']['arguments']['dialogue']['intent'] == 'product_detail'
    assert task.constraints['required_features'] == FIXTURE['constraints']['required_features']
