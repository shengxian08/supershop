# ruff: noqa: RUF001
"""A complete authorized candidate query advances to model selection, not a cached requery."""
import copy
import json
from dataclasses import replace
from typing import Any, cast

import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
)
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_search import recommendation_query_complete
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolSuccess,
    to_json_object,
)
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation


def final_answer() -> ModelAnswer:
    return ModelAnswer(content=json.dumps({
        'outcome': 'answer', 'content': '先按公开资料挑了三款。', 'facts': [],
        'recommendations': [
            {'product_id': str(IDS[index]), 'reason': reason,
             'fact_refs': [{'tool_call_id': 'search', 'path': f'items.{index}.description'}]}
            for index, reason in (
                (3, '如果你需要桌面打字，可看这款；公开介绍提到桌面工作与书写。'),
                (0, '如果你关注日常携带，可看这款；公开介绍提到日常携带。'),
                (2, '如果你需要收纳随身小物，可看这款；公开介绍提到收纳随身小物。'),
            )
        ],
    }, ensure_ascii=False))


async def run_search(
    *, has_more: bool = False, query_terms: list[str] | None = None,
    enabled: bool = True,
) -> tuple[AgentRunSuccess, ScriptedModelProvider, StubTool]:
    output = cast(dict[str, Any], json.loads(observation().model_dump_json())['output'])
    output['has_more'] = has_more
    tool = StubTool('search_products_filtered', output=copy.deepcopy(output))
    arguments: dict[str, Any] = {'query': '', 'limit': 20, 'dialogue': {
        'intent': 'recommend', 'updates': {}, 'evidence': {},
        'evidence_source': 'current_user_message',
    }}
    if query_terms is not None:
        arguments['query_terms'] = query_terms
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest(tool_call_id='search', name=tool.definition.name,
            arguments=to_json_object(arguments))),
        final_answer(),
    ])
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=enabled)
    result = await agent.run(run_id=RUN_ID, user_message='推荐三款商品', task_mode='shopping',
        tool_context=TOOL_CONTEXT, references=SessionReferences())
    assert isinstance(result, AgentRunSuccess), result
    observed = next(m.result for m in provider.requests[1].messages
                    if isinstance(m, ToolResultMessage))
    assert isinstance(observed, ToolSuccess), observed
    return result, provider, tool


@pytest.mark.asyncio
async def test_complete_query_removes_tools_but_keeps_grounded_model_choice_order() -> None:
    result, provider, tool = await run_search()
    assert provider.requests[0].tools and provider.requests[1].tools == ()
    assert result.model_steps == 2 and result.tool_calls == 1 and len(tool.calls) == 1
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert not task.issues
    assert [r.product_id for r in task.recommendations] == [IDS[3], IDS[0], IDS[2]]


@pytest.mark.asyncio
@pytest.mark.parametrize('narrowed', [False, True])
async def test_repaired_fresh_search_restores_provider_schema_for_recommendations(
    narrowed: bool,
) -> None:
    output = cast(dict[str, Any], json.loads(observation().model_dump_json())['output'])
    tool = StubTool('search_products_filtered', output=output)
    arguments = {'query': '', 'limit': 20}
    if narrowed:
        arguments['query_terms'] = ['机械键盘']
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest(
            tool_call_id='rejected', name=tool.definition.name, arguments=to_json_object(arguments),
        )),
        ModelToolCall(request=ToolCallRequest(
            tool_call_id='search', name=tool.definition.name, arguments=to_json_object({
                **arguments, 'dialogue': {
                    'decision_version': 2, 'intent': 'recommend', 'updates': {}, 'evidence': {},
                    'revision_mode': None, 'revision_reference': None, 'revision_target': None,
                },
            }),
        )),
        final_answer(),
    ])
    agent = runtime(provider, tool)
    agent._options = replace(
        agent._options, shopping_dialogue_v2_enabled=True, shopping_decision_version=2,
    )
    result = await agent.run(run_id=RUN_ID, user_message='推荐三款商品', task_mode='shopping',
        tool_context=TOOL_CONTEXT, references=SessionReferences())
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == 'verified'
    assert [r.product_id for r in task.recommendations] == [IDS[3], IDS[0], IDS[2]]
    assert result.model_steps == 3 and result.tool_calls == 1 and len(tool.calls) == 1
    initial, repair, synthesis = provider.requests
    assert initial.output_format == 'json_schema'
    assert repair.output_format == 'json_object'
    assert synthesis.output_format == 'json_schema' and synthesis.output_schema is not None
    system = synthesis.messages[0]
    assert isinstance(system, SystemMessage)
    assert '<REJECTED_SHOPPING_DATA>' not in system.content
    assert bool(synthesis.tools) is narrowed


@pytest.mark.asyncio
@pytest.mark.parametrize('kwargs', [
    {'has_more': True}, {'query_terms': ['键盘']}, {'enabled': False},
])
async def test_unfinished_narrowed_and_legacy_queries_keep_tools(kwargs: dict[str, Any]) -> None:
    _, provider, _ = await run_search(**kwargs)
    assert provider.requests[1].tools


@pytest.mark.parametrize('case', [
    'more', 'unknown_more', 'truncated', 'wrong_call', 'wrong_tool', 'narrowed',
    'insufficient_count', 'out_of_stock', 'duplicate', 'invalid_id', 'bool_price',
    'unknown_hard_spec', 'unverified_feature', 'mismatched_filter',
])
def test_only_complete_current_qualified_query_can_end_tool_selection(case: str) -> None:
    from ecommerce_agent.tools.contracts import ToolSuccess

    output = cast(dict[str, Any], json.loads(observation().model_dump_json())['output'])
    arguments: dict[str, Any] = {'query': '', 'limit': 20}
    constraints: dict[str, Any] = {}
    count = 3
    call = 'search'
    name = 'search_products_filtered'
    if case == 'more':
        output['has_more'] = True
    elif case == 'unknown_more':
        output.pop('has_more')
    elif case == 'truncated':
        output['truncated'] = True
    elif case == 'wrong_call':
        call = 'other'
    elif case == 'wrong_tool':
        name = 'get_product_detail'
    elif case == 'narrowed':
        arguments['query_terms'] = ['键盘']
    elif case == 'insufficient_count':
        count = 5
    elif case == 'out_of_stock':
        for item in output['items'][:3]:
            item['available'] = 0
    elif case == 'duplicate':
        output['items'][1]['product_id'] = output['items'][0]['product_id']
    elif case == 'invalid_id':
        output['items'][0]['product_id'] = 'not-a-product-id'
    elif case == 'bool_price':
        output['items'][0]['price_minor'] = True
    elif case == 'unknown_hard_spec':
        constraints['noise_cancelling'] = False
        arguments['noise_cancelling'] = False
    elif case == 'unverified_feature':
        constraints['required_features'] = ['静音']
    elif case == 'mismatched_filter':
        arguments['max_price_minor'] = 20000
        arguments['currency'] = 'CNY'
    observed = ToolSuccess(tool_call_id=call, tool_name=name, output=to_json_object(output))
    request = ToolCallRequest(tool_call_id='search', name='search_products_filtered',
                              arguments=to_json_object(arguments))
    assert not recommendation_query_complete(request, observed, constraints=constraints,
        preference_fields=(), requested_count=count)


@pytest.mark.parametrize('soft', [True, False])
def test_soft_purpose_does_not_become_a_hard_specification(soft: bool) -> None:
    arguments = {'query': '', 'limit': 20, 'preferred_use_case' if soft else 'use_case': 'office'}
    assert recommendation_query_complete(
        ToolCallRequest(tool_call_id='search', name='search_products_filtered',
                        arguments=to_json_object(arguments)), observation(),
        constraints={'use_case': 'office'}, preference_fields=('use_case',) if soft else (),
        requested_count=3,
    ) is soft


def test_catalog_more_is_distinct_from_truncation_of_current_query() -> None:
    observed = observation()
    data = cast(dict[str, Any], json.loads(observed.model_dump_json())['output'])
    observed = observed.model_copy(update={'output': to_json_object({
        **data, 'has_more_in_catalog': True,
    })})
    assert recommendation_query_complete(
        ToolCallRequest(tool_call_id='search', name='search_products_filtered',
                        arguments=to_json_object({'query': '', 'limit': 20})), observed,
        constraints={}, preference_fields=(), requested_count=3,
    )
