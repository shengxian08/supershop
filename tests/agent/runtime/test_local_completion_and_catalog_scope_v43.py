"""Sufficient local query evidence and catalog-scope honesty on actual public failures."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_search import recommendation_query_complete
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolSuccess,
    to_json_object,
    to_mutable_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_complete_local_and_numeric_v38 import SWAP as EARLIER_POOL
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE = json.loads((Path(__file__).parent
                     / 'fixtures/v42_public_completion_and_catalog_scope.json')
                    .read_text(encoding='utf-8'))


def query(key: str = 'completion') -> tuple[Any, ...]:
    case = FIXTURE[key]
    previous = Presentation.model_validate(case['previous'])
    saved = next(b.data for b in previous.blocks if isinstance(b, TaskOutcomeBlock))
    refs = SessionReferences.model_validate({'selected_task': 'shopping',
        'selected_constraints': saved.constraints, 'preference_fields': saved.preference_fields,
        'candidate_product_ids': [r.product_id for r in saved.recommendations]})
    decision = DialogueDecision(case['message'], 'shopping', refs, shopping_v2=True)
    decision.activate_semantic_authority()
    prepared = decision.prepare(ToolCallRequest.model_validate(case['request']))
    observed = ToolSuccess.model_validate(case['observed_reconstructed'])
    return case, previous, saved, refs, decision, prepared, observed


def completion(alter: str | None = None) -> bool:
    case, previous, saved, _refs, decision, request, result = query()
    args = to_mutable_json_object(request.arguments)
    output = copy.deepcopy(case['observed_reconstructed']['output'])
    constraints = copy.deepcopy(decision.constraints)
    old = {str(r.product_id) for r in saved.recommendations}
    if alter in ('has_more', 'truncated'):
        output[alter] = True
    elif alter == 'missing_retained':
        output['items'] = [r for r in output['items']
                           if r['product_id'] != str(saved.recommendations[0].product_id)]
    elif alter == 'no_alternative':
        output['items'] = [r for r in output['items'] if r['product_id'] in old]
    elif alter == 'wrong_hard_filter':
        args['max_price_minor'] = 10000
    elif alter == 'drop_exclusion':
        args.pop('exclude_terms')
    elif alter == 'stored_query':
        constraints['query'] = '键盘'
    elif alter == 'stored_terms':
        constraints['query_terms'] = ['收纳']
    elif alter == 'query_mismatch':
        args['query_terms'] = ['收纳']
    elif alter == 'not_local':
        previous = None
    elif alter in ('source_use', 'unsourced_use'):
        args['query_terms'] = ['没有文字匹配']
        for row in output['items']:
            row['specifications'] = {'use_cases': ['office']}
            if alter == 'source_use':
                row['specifications']['source'] = 'controlled published demo use'
    request = request.model_copy(update={'arguments': to_json_object(args)})
    result = result.model_copy(update={'output': to_json_object(output)})
    return recommendation_query_complete(request, result, constraints=constraints,
        preference_fields=tuple(decision.preference_fields),
        requested_count=decision.requested_count,
        previous=previous, user_message=case['message'])


def test_actual_valid_four_term_query_already_has_complete_replacement_evidence() -> None:
    assert completion()


@pytest.mark.parametrize('alter', [
    'has_more', 'truncated', 'missing_retained', 'no_alternative', 'wrong_hard_filter',
    'drop_exclusion', 'stored_query', 'stored_terms', 'query_mismatch',
    'not_local', 'unsourced_use',
])
def test_local_completion_does_not_relax_evidence_or_verified_conditions(alter: str) -> None:
    assert not completion(alter)


def test_discovery_can_use_genuinely_sourced_published_preferred_use() -> None:
    assert completion('source_use')


def test_earlier_frozen_keyword_pool_is_sufficient_without_a_second_canonical_search() -> None:
    old = EARLIER_POOL
    previous = Presentation.model_validate(old['previous'])
    saved = next(b.data for b in previous.blocks if isinstance(b, TaskOutcomeBlock))
    proposed = copy.deepcopy(old['requests'][0])
    proposed['arguments'].pop('dialogue')
    request = ToolCallRequest.model_validate(proposed)
    observed = ToolSuccess(tool_call_id=request.tool_call_id, tool_name=request.name,
                           output=to_json_object(copy.deepcopy(old['query_outputs'][0])))
    assert recommendation_query_complete(request, observed, constraints=saved.constraints,
        preference_fields=saved.preference_fields, requested_count=None,
        previous=previous, user_message=old['message'])


@pytest.mark.asyncio
@pytest.mark.parametrize('plain_first', [False, True])
async def test_current_query_closes_tools_and_preserves_the_existing_single_correction(
    plain_first: bool,
) -> None:
    case, previous, saved, refs, _decision, _request, _result = query()
    responses: list[ModelToolCall | ModelAnswer] = [
        ModelToolCall(request=ToolCallRequest.model_validate(case['request']))]
    if plain_first:
        responses.append(ModelAnswer(content=next(e['content'] for e in case['public_events']
                                                  if e['kind'] == 'answer')))
    responses.append(ModelAnswer(content=json.dumps(case['controlled_json'], ensure_ascii=False)))
    provider = _SequenceProvider(*responses)
    search = StubTool('search_products_filtered', output=cast(
        dict[str, ToolJsonValue], case['observed_reconstructed']['output']))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32_768)
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(0.5, 65_536))
    result = await agent.run(run_id=RUN_ID, user_message=case['message'], task_mode='shopping',
        references=refs, previous_recommendation=previous, tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.answer_origin == 'grounded' and task.recommendations
    assert result.model_steps == (3 if plain_first else 2) and result.tool_calls == 1
    assert len(search.calls) == 1 and all(not r.tools for r in provider.requests[1:])
    assert provider.requests[1].output_format == 'json_object'
    assert task.recommendations[0].product_id == saved.recommendations[0].product_id
    assert task.recommendations[2].product_id == saved.recommendations[2].product_id


@pytest.mark.parametrize('opening', [
    '当前目录中符合条件且可核实的就是这三件。',
    '全店符合条件的只有这三款。', '整个商品目录里仅剩这3件符合条件。',
    '全店符合条件的商品总共三件。',
    '全店可能只有这三件，但全店符合条件的商品总共三件。',
    '之前说“全店只有这三件”，这个说法不准确，但全店只有三件。',
])
def test_partial_query_does_not_prove_whole_catalog_exhaustion(opening: str) -> None:
    case, previous, _saved, _refs, decision, _request, result = query('catalog_scope')
    public = json.loads(case['public_json'])
    public['content'] = opening
    text, checked = verify_shopping_answer(json.dumps(public, ensure_ascii=False), (result,),
        intent='revise_recommendation', constraints=decision.constraints,
        preference_fields=tuple(decision.preference_fields), previous=previous,
        requested_count=decision.requested_count, user_message=case['message'])
    assert opening not in text and checked.data.outcome == 'verified'
    assert [str(r.product_id) for r in checked.data.recommendations] == [
        r['product_id'] for r in public['recommendations']]
    assert [r.reason for r in checked.data.recommendations] == [
        r['reason'] for r in public['recommendations']]
    assert '149.00元以内' in text


@pytest.mark.parametrize('opening', [
    '本次搜索找到这三件。', '这三件是当前推荐清单，目录可能还有其他选择。',
    '不能据此断言目录只有这三件。', '目录只有这三件的说法不准确。',
    '全店未必只有这三件。',
    '全店可能只有这三件。', '目前无法确定全店是否只有这三件。',
    '之前说“全店只有这三件”，这个说法不准确。',
])
def test_shortlist_scope_and_correction_of_exhaustiveness_are_preserved(opening: str) -> None:
    case, previous, _saved, _refs, decision, _request, result = query('catalog_scope')
    public = json.loads(case['public_json'])
    public['content'] = opening
    text, checked = verify_shopping_answer(json.dumps(public, ensure_ascii=False), (result,),
        intent='revise_recommendation', constraints=decision.constraints,
        preference_fields=tuple(decision.preference_fields), previous=previous,
        requested_count=decision.requested_count, user_message=case['message'])
    assert opening in text and checked.data.answer_origin == 'grounded'


@pytest.mark.asyncio
async def test_actual_bad_opening_is_removed_without_another_model_call_or_new_selection() -> None:
    case, previous, _saved, refs, _decision, _request, _result = query('catalog_scope')
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(case['request'])),
        ModelAnswer(content=case['public_json']))
    search = StubTool('search_products_filtered', output=cast(
        dict[str, ToolJsonValue], case['observed_reconstructed']['output']))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32_768)
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(0.5, 65_536))
    result = await agent.run(run_id=RUN_ID, user_message=case['message'], task_mode='shopping',
        references=refs, previous_recommendation=previous, tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None and result.model_steps == 2 and result.tool_calls == 1
    assert '当前目录中符合条件且可核实的就是这三件' not in result.answer
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert [str(r.product_id) for r in task.recommendations] == [
        r['product_id'] for r in json.loads(case['public_json'])['recommendations']]
