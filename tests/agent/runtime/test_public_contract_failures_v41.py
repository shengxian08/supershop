"""Preserve historical evidence, explicit choices, and valid comparison conditions."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_semantic_authority_v16 import authoritative

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v40_public_contract_failures.json')
                     .read_text(encoding='utf-8'))


def answer(case: dict[str, Any], index: int = -1) -> dict[str, Any]:
    messages = [e['content'] for e in case['public_events'] if e['kind'] == 'answer']
    value = json.loads(messages[index])
    # Production consumes dialogue before passing the envelope to its verifier.
    value.pop('dialogue', None)
    return cast(dict[str, Any], value)


def test_public_explanation_preserves_the_entire_original_reference_set() -> None:
    case = FIXTURE['explanation']
    previous = Presentation.model_validate(case['previous'])
    saved = next(b.data for b in previous.blocks if isinstance(b, TaskOutcomeBlock))
    public = answer(case)
    text, block = verify_shopping_answer(json.dumps(public, ensure_ascii=False), (),
        intent='explain_recommendation', constraints=saved.constraints, previous=previous,
        user_message=case['message'], structured_explanation_requested=True)
    assert block.data.answer_origin == 'grounded' and not block.data.issues
    assert [r.fact_refs for r in block.data.recommendations] == [
        r.fact_refs for r in saved.recommendations]
    assert [r.reason for r in block.data.recommendations] == [
        r['reason'] for r in public['recommendations']]
    assert all(r['reason'] in text for r in public['recommendations'])
    assert block.data.recommendation_source_run_id == saved.recommendation_source_run_id


def test_actual_public_detail_read_decision_cannot_discard_an_explicit_choice() -> None:
    case = FIXTURE['detail']
    decision = authoritative(case['message'])
    request = next(e['request'] for e in case['public_events'] if e['kind'] == 'tool')
    with pytest.raises(ValueError, match='selection'):
        decision.validate_metadata(request['arguments']['dialogue'])
    assert not decision.semantic_confirmed and not decision.explicit_selection


@pytest.mark.parametrize('selection', ['read', None])
@pytest.mark.parametrize('following', [
    '先查看详情', '先查看第二款详情', '先查看它的详情', '先了解一下详情',
])
def test_omitted_or_read_selection_needs_correction_for_a_current_ordinal_choice(
    selection: str | None, following: str,
) -> None:
    decision = authoritative('我选刚才三款里的第二款，' + following)
    with pytest.raises(ValueError, match='selection'):
        decision.validate_metadata({'intent': 'product_detail', 'updates': {}, 'evidence': {},
            'selection': selection, 'evidence_source': 'current_user_message'})
    assert not decision.semantic_confirmed


@pytest.mark.parametrize('message', [
    '不要选第二款，查看第一款详情', '我不选第二款，只查看详情',
    '如果我选第二款，能先查看详情吗？', '我选第二款的话，怎么查看资料？',
    '我选择先查看第二款详情', '我选的第二款价格多少？',
    '他说我选第二款，先看看资料', '“我选第二款”只是举例，先查看详情',
    '不是我选第二款，先查看资料',
    '我选第二款，取消选择，先查看详情', '我选第二款，算了先不选，查看详情',
    '我选第二款只是举例，查看详情', '我选第二款有什么特点？',
    '比如，我选第二款，先查看详情', '假如，我选第二款，先查看详情',
    '他说，我选第二款，先查看详情', '我选过的第二款，先查看详情',
    '我选择过的第二款，先查看详情', '我选不了第二款，先查看详情',
    '我选第二款，先查看第一款详情',
])
def test_negations_hypotheses_read_actions_and_reported_choices_stay_read_only(
    message: str,
) -> None:
    decision = authoritative(message)
    decision.validate_metadata({'intent': 'product_detail', 'updates': {}, 'evidence': {},
        'selection': 'read', 'evidence_source': 'current_user_message'})
    assert decision.semantic_confirmed and not decision.explicit_selection


@pytest.mark.asyncio
async def test_runtime_corrects_public_wrong_read_before_the_single_detail_tool() -> None:
    case = FIXTURE['detail']
    original = next(e['request'] for e in case['public_events'] if e['kind'] == 'tool')
    corrected = copy.deepcopy(original)
    corrected['tool_call_id'] = 'corrected-selection'
    corrected['arguments']['dialogue']['selection'] = 'select'
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(original)),
        ModelToolCall(request=ToolCallRequest.model_validate(corrected)),
        ModelAnswer(content='{"outcome":"unknown","content":"详情资料"}'))
    tool = StubTool('get_product_detail',
                    output=cast(dict[str, ToolJsonValue], case['detail_observed']))
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32_768)
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65_536))
    previous = Presentation.model_validate(case['previous'])
    saved = next(b.data for b in previous.blocks if isinstance(b, TaskOutcomeBlock))
    result = await agent.run(run_id=RUN_ID, user_message=case['message'], task_mode='shopping',
        tool_context=TOOL_CONTEXT, previous_recommendation=previous,
        references=SessionReferences(candidate_product_ids=tuple(
            r.product_id for r in saved.recommendations)))
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.selected_product_id == UUID(original['arguments']['product_id'])
    assert len(tool.calls) == 1 and result.tool_calls == 1 and result.model_steps == 2
    assert tool.calls[0][1]['product_id'] == original['arguments']['product_id']


def comparison(
    payload: dict[str, Any], key: str = 'comparison',
) -> tuple[str, TaskOutcomeBlock]:
    case = FIXTURE[key]
    proposed = copy.deepcopy(next(e['request'] for e in case['public_events'] if e['kind']=='tool'))
    proposed['arguments'].pop('dialogue', None)
    proposed['arguments'].pop('interaction', None)
    return verify_shopping_comparison(json.dumps(payload, ensure_ascii=False),
        (ToolSuccess.model_validate(case['observed_reconstructed']),),
        constraints=case['constraints'], user_message=case['message'],
        requests=(ToolCallRequest.model_validate(proposed),), structured_response_requested=True)


@pytest.mark.parametrize('key', ['comparison', 'comparison_selection'])
def test_actual_public_corrected_comparison_preserves_natural_preference_consideration(
    key: str,
) -> None:
    public = answer(FIXTURE[key])
    text, checked = comparison(public, key)
    assert checked.data.answer_origin == 'grounded' and not checked.data.issues
    assert checked.data.comparison_details is not None
    assert all(i['reason'] in text for i in public['comparison']['groups'][0]['items'])


@pytest.mark.parametrize('prefix', [
    '如果你优先考虑预算和重量', '若更考虑花费与续航', '如果考虑价格、重量及续航',
])
def test_non_product_consideration_is_a_condition_not_a_product_target(prefix: str) -> None:
    public = answer(FIXTURE['comparison'])
    item = public['comparison']['groups'][0]['items'][0]
    item['reason'] = prefix + '，公开规格为249元、210克、续航32小时；不支持降噪。'
    _text, checked = comparison(public)
    assert checked.data.answer_origin == 'grounded' and not checked.data.issues


@pytest.mark.parametrize('claim', [
    '如果优先考虑预算和重量，价格999元。',
    '如果优先考虑预算和重量，重量999克。',
    '如果优先考虑预算和重量，支持降噪。',
    '如果优先考虑预算和重量，保证通话清晰。',
    '如果优先考虑预算和重量，可以考虑不存在的耳机。',
])
def test_consideration_conditions_cannot_exempt_wrong_facts_or_unknown_products(claim: str) -> None:
    public = answer(FIXTURE['comparison'])
    public['comparison']['groups'][0]['items'][0]['reason'] = claim
    _text, checked = comparison(public)
    assert checked.data.answer_origin == 'fallback' and checked.data.issues


def test_first_public_comparison_still_needs_its_cross_product_reason_corrected() -> None:
    _text, checked = comparison(answer(FIXTURE['comparison'], 0))
    assert checked.data.answer_origin == 'fallback' and checked.data.issues


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['comparison', 'comparison_selection'])
async def test_both_public_comparisons_complete_with_the_existing_single_correction(
    key: str,
) -> None:
    case = FIXTURE[key]
    call = next(e['request'] for e in case['public_events'] if e['kind'] == 'tool')
    provider = _SequenceProvider(ModelToolCall(request=ToolCallRequest.model_validate(call)),
        *(ModelAnswer(content=e['content']) for e in case['public_events'] if e['kind']=='answer'))
    observed = case['observed_reconstructed']['output']
    tool = StubTool('compare_products', output=cast(dict[str, ToolJsonValue], observed))
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32_768)
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65_536))
    result = await agent.run(run_id=RUN_ID, user_message=case['message'], task_mode='shopping',
        tool_context=TOOL_CONTEXT, references=SessionReferences(
            candidate_product_ids=tuple(UUID(i) for i in call['arguments']['product_ids'])))
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.answer_origin == 'grounded' and task.comparison_details is not None
    assert result.model_steps == 3 and result.tool_calls == 1 and len(tool.calls) == 1
    public = answer(case)
    assert all(i['reason'] in result.answer for i in public['comparison']['groups'][0]['items'])
