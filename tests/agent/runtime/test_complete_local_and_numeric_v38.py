"""Public failures: a complete local swap can finish; known mass is not unknown experience."""
# ruff: noqa: RUF001
import copy
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelToolCall,
    SystemMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.dialogue import replacement_reference
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import _unsupported_text, verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_search import recommendation_query_complete
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    build_openai_responses_request,
)
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    ToolSuccess,
    to_json_object,
    to_mutable_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE_PATH = Path(__file__).parent / 'fixtures/v37_public_completion_and_absence.json'
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
SWAP = FIXTURE['replacement']
PREVIOUS = Presentation.model_validate(SWAP['previous'])
SAVED = next(block.data for block in PREVIOUS.blocks if isinstance(block, TaskOutcomeBlock))


@pytest.mark.parametrize('with_tools', [False, True])
def test_wire_disables_tool_calls_when_the_runtime_has_finished_tool_selection(
    with_tools: bool,
) -> None:
    tools = (StubTool('search_products_filtered').definition,) if with_tools else ()
    request = ModelRequest(
        messages=(SystemMessage(content='Return JSON.'), UserMessage(content='{}')),
        tools=tools, output_format='json_object', reasoning_effort='high',
    )
    wire = build_openai_responses_request(request, 'deepseek-flash', 4096)
    assert wire['tool_choice'] == ('auto' if with_tools else 'none')
    assert wire['reasoning'] == {'effort': 'high'} and wire['max_output_tokens'] == 4096
    assert wire['text'] == {'format': {'type': 'json_object'}}


def test_exact_grouped_missing_mass_is_rejected_before_the_unknown_clause_shortcut() -> None:
    case = FIXTURE['explanation']
    previous = Presentation.model_validate(case['previous'])
    task = next(block.data for block in previous.blocks if isinstance(block, TaskOutcomeBlock))
    root = json.loads(case['content'])
    root.pop('dialogue')
    _, checked = verify_shopping_answer(json.dumps(root, ensure_ascii=False), (),
        intent='explain_recommendation', constraints=task.constraints, previous=previous,
        user_message=case['message'], structured_explanation_requested=True)
    assert checked.data.issues and checked.data.answer_origin == 'fallback'


@pytest.mark.parametrize('phrase', [
    '重量等佩戴感受仍无公开说明。', '没有公开重量和佩戴资料。',
    '重量相关数据尚未提供。', '续航与舒适度均无明确资料。', '重量与续航都未知。',
    '重量与实际佩戴感受均未提供。', '重量和是否适合久戴都未知。',
    '我的背包重量和续航都未知。', '不是说重量资料未提供而是续航资料未提供。',
])
def test_known_numeric_data_cannot_be_bundled_with_missing_experience(phrase: str) -> None:
    subject: dict[str, object] = {'name': '耳机', 'specifications.weight_g': 265,
                                 'specifications.battery_hours': 48}
    assert _unsupported_text(phrase, [subject], {}, historical=True)


@pytest.mark.parametrize('phrase', [
    '佩戴舒适度未知。', '重量对佩戴体验的影响未知。', '重量是否适合你仍无法判断。',
    '实测重量尚未提供。', '实际续航没有测试报告。', '不是说重量资料未提供。',
    '公开重量265克，长时间佩戴感受仍未提供。',
    '重量的测量方法尚未提供。', '我的背包重量尚未提供。',
    '重量与佩戴舒适度的关系未知。', '重量的实际测量值未知。',
])
def test_known_numbers_do_not_prove_subjective_effects_or_real_measurements(phrase: str) -> None:
    subject: dict[str, object] = {'name': '耳机', 'specifications.weight_g': 265,
                                 'specifications.battery_hours': 48}
    assert not _unsupported_text(phrase, [subject], {}, historical=True)


def test_genuinely_unknown_numeric_specs_stay_unknown() -> None:
    subject: dict[str, object] = {'name': '耳机', 'specifications.weight_g': None,
                                 'specifications.battery_hours': None}
    assert not _unsupported_text('重量与续航都未知。', [subject], {}, historical=True)


def query_request(index: int = 1) -> ToolCallRequest:
    value = copy.deepcopy(SWAP['requests'][index])
    value['arguments'].pop('dialogue')
    return ToolCallRequest.model_validate(value)


def complete(
    output: dict[str, Any], *, message: str = SWAP['message'], count: int | None = None,
    previous: Presentation = PREVIOUS, arguments: dict[str, Any] | None = None,
    constraints: dict[str, Any] | None = None,
) -> bool:
    request = query_request()
    if arguments is not None:
        request = request.model_copy(update={'arguments': to_json_object(arguments)})
    return recommendation_query_complete(request, ToolSuccess(tool_call_id=request.tool_call_id,
        tool_name=request.name, output=to_json_object(output)),
        constraints=SAVED.constraints if constraints is None else constraints,
        preference_fields=SAVED.preference_fields, requested_count=count,
        previous=previous, user_message=message)


def test_public_complete_query_contains_every_unchanged_id_and_distinct_alternatives() -> None:
    assert complete(copy.deepcopy(SWAP['query_outputs'][1]))


def test_cross_clause_replacement_refers_to_the_single_explicit_old_position() -> None:
    assert replacement_reference(SWAP['message'], 3) == (True, 1)
    assert replacement_reference('第二件挺好，别换掉它', 3) == (False, None)
    assert replacement_reference('第二件挺好，不需要换掉它', 3) == (False, None)


@pytest.mark.parametrize(('message', 'expected'), [
    ('第二件不想要，换掉它；第三件也不想要，换掉它', (True, None)),
    ('换掉第二件；第三件也不想要，换掉它', (True, None)),
    ('第二件挺好，不要再换掉它', (False, None)),
    ('第二件挺好，别再换掉它', (False, None)),
    ('第二件挺好，不要贸然换掉它', (False, None)),
    ('第二件不想要，换掉它，不用再换掉它', (True, 1)),
])
def test_all_anaphoric_targets_and_action_local_negation_are_resolved(
    message: str, expected: tuple[bool, int | None],
) -> None:
    assert replacement_reference(message, 3) == expected


@pytest.mark.parametrize('case', [
    'missing_unchanged', 'no_alternative', 'out_of_stock_unchanged', 'duplicate_alias',
    'truncated', 'more', 'incomplete_previous', 'new_count', 'ambiguous_target', 'narrowed',
    'hard_conflict',
])
def test_incomplete_or_conflicting_local_evidence_cannot_end_planning(case: str) -> None:
    output = copy.deepcopy(SWAP['query_outputs'][1])
    old = {str(item.product_id) for item in SAVED.recommendations}
    kwargs: dict[str, Any] = {}
    if case == 'missing_unchanged':
        output['items'] = [row for row in output['items']
                           if row['product_id'] != str(SAVED.recommendations[0].product_id)]
    elif case == 'no_alternative':
        output['items'] = [row for row in output['items'] if row['product_id'] in old]
    elif case == 'out_of_stock_unchanged':
        next(row for row in output['items']
             if row['product_id'] == str(SAVED.recommendations[0].product_id))['available'] = 0
    elif case == 'duplicate_alias':
        row = copy.deepcopy(output['items'][0])
        row['product_id'] = '{' + str(UUID(row['product_id'])) + '}'
        output['items'].append(row)
    elif case == 'truncated':
        output['truncated'] = True
    elif case == 'more':
        output['has_more'] = True
    elif case == 'incomplete_previous':
        kwargs['previous'] = PREVIOUS.model_copy(update={'truncated': True})
    elif case == 'new_count':
        kwargs['count'] = 4
    elif case == 'ambiguous_target':
        kwargs['message'] = '换掉第二件，再换掉第三件'
    elif case == 'narrowed':
        kwargs['arguments'] = {**to_mutable_json_object(query_request().arguments),
                               'query_terms': ['收纳']}
    else:
        kwargs['constraints'] = {**SAVED.constraints, 'max_price_minor': 10000, 'currency': 'CNY'}
        kwargs['arguments'] = {**to_mutable_json_object(query_request().arguments),
                               'max_price_minor': 10000, 'currency': 'CNY'}
    assert not complete(output, **kwargs)


class SequenceSearch(StubTool):
    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, ToolJsonValue],
    ) -> BaseModel:
        output = copy.deepcopy(SWAP['query_outputs'][len(self.calls)])
        if not self.calls:
            # Controlled incomplete first response. The frozen public first
            # keyword pool actually contains both retained IDs plus a new bag
            # and is now correctly sufficient without another catalog query.
            output['items'] = [row for row in output['items']
                if row['product_id'] != str(SAVED.recommendations[0].product_id)]
        self.output = cast(dict[str, ToolJsonValue], output)
        return await super().invoke(context=context, arguments=arguments)


def final_answer() -> ModelAnswer:
    rows = SWAP['query_outputs'][1]['items']
    old = {str(item.product_id) for item in SAVED.recommendations}
    new = next(row for row in rows if row['product_id'] not in old and '收纳包' in row['name'])
    identities = [str(SAVED.recommendations[0].product_id), new['product_id'],
                  str(SAVED.recommendations[2].product_id)]
    reasons = [SAVED.recommendations[0].reason,
               '若需办公时收纳随身小物，可考虑这款；公开介绍提到装下随身小物，容量尚未提供。',
               SAVED.recommendations[2].reason]
    positions = {row['product_id']: index for index, row in enumerate(rows)}
    return ModelAnswer(content=json.dumps({
        'outcome': 'answer', 'content': '只替换第二件，第一和第三件保留。', 'facts': [],
        'recommendations': [{
            'product_id': identity, 'reason': reason,
            'fact_refs': [{'tool_call_id': SWAP['requests'][1]['tool_call_id'],
                           'path': f'items.{positions[identity]}.description'}],
        } for identity, reason in zip(identities, reasons, strict=True)],
    }, ensure_ascii=False))


@pytest.mark.parametrize('message', [
    '第二件挺好，不要再换掉它', '第二件挺好，别再换掉它',
    '第二件挺好，不要贸然换掉它',
])
def test_model_confirmed_revision_cannot_replace_an_explicitly_preserved_position(
    message: str,
) -> None:
    request = query_request()
    observed = ToolSuccess(tool_call_id=request.tool_call_id, tool_name=request.name,
                           output=to_json_object(SWAP['query_outputs'][1]))
    _, checked = verify_shopping_answer(final_answer().content, (observed,),
        intent='revise_recommendation', constraints=SAVED.constraints,
        preference_fields=SAVED.preference_fields, previous=PREVIOUS,
        user_message=message, requested_count=3)
    assert checked.data.issues and checked.data.outcome == 'unknown'


@pytest.mark.asyncio
async def test_only_the_complete_local_query_moves_to_model_choice_without_more_tools() -> None:
    tool = SequenceSearch('search_products_filtered')
    provider = ScriptedModelProvider([
        *(ModelToolCall(request=ToolCallRequest.model_validate(item)) for item in SWAP['requests']),
        final_answer(),
    ])
    agent = runtime(provider, tool)
    # The exact ten-product public reconstruction exceeds the generic 4KB helper;
    # retain the application's existing 64KB tool-result limit, not a new limit.
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65_536))
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message=SWAP['message'], task_mode='shopping',
        tool_context=TOOL_CONTEXT, previous_recommendation=PREVIOUS,
        references=SessionReferences.model_validate({'selected_task': 'shopping',
            'selected_constraints': SAVED.constraints,
            'preference_fields': SAVED.preference_fields}))
    assert isinstance(result, AgentRunSuccess), result
    assert provider.requests[1].tools and provider.requests[2].tools == ()
    final = provider.requests[2]
    assert final.output_format == 'json_object' and final.output_schema is None
    first_schema = provider.requests[1].output_schema
    assert first_schema is not None
    system = final.messages[0]
    assert isinstance(system, SystemMessage)
    schema = json.loads(system.content.split('<SHOPPING_RESPONSE_SCHEMA_DATA>', 1)[1].split(
        '</SHOPPING_RESPONSE_SCHEMA_DATA>', 1)[0])
    assert schema == to_mutable_json_object(first_schema)
    assert result.model_steps == 3 and result.tool_calls == 2 and len(tool.calls) == 2
    assert '局部替换' in system.content
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.outcome == 'verified' and not task.issues
    assert task.recommendations[0].product_id == SAVED.recommendations[0].product_id
    assert task.recommendations[2].product_id == SAVED.recommendations[2].product_id
    assert task.recommendations[1].product_id not in {
        item.product_id for item in SAVED.recommendations}
