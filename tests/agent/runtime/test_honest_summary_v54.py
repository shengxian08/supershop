"""A literal checked exclusion cannot erase an honest answer about unknown habits."""
# ruff: noqa: RUF001
import copy
import json
import re
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.models import ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_comparison_restatement_v54 import FIXTURE
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, options, runtime

INITIAL = FIXTURE['initial']
NATIVE = json.loads(INITIAL['native_answer'])
OLD_TASK = next(block['data'] for block in INITIAL['observed_presentation']['blocks']
                if block['kind'] == 'agent_task')


def checked(summary: str) -> tuple[str, Any]:
    answer = copy.deepcopy(NATIVE)
    answer['content'] = summary
    return verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(INITIAL['reconstructed_observation']),),
        intent='recommend', constraints=OLD_TASK['constraints'],
        preference_fields=tuple(OLD_TASK['preference_fields']),
        user_message=INITIAL['message'], requested_count=2, count_mode='specified',
        run_id=UUID(OLD_TASK['recommendation_source_run_id']))


@pytest.mark.parametrize('summary', [
    NATIVE['content'],
    '我不了解你平常的使用习惯，这次只按“周末短途出门、每件400元以内”做了两件通用初选。',
])
def test_actual_honest_summary_and_positive_control_keep_verified_choices(summary: str) -> None:
    text, block = checked(summary)
    assert block.data.outcome == 'verified', block.data.issues
    assert block.data.summary == summary and summary in text
    assert not block.data.issues
    assert [item.model_dump(mode='json') for item in block.data.recommendations] == NATIVE[
        'recommendations']
    assert all(item['reason'] in text for item in NATIVE['recommendations'])


def test_current_budget_and_exclusions_do_not_answer_a_long_term_habit_question() -> None:
    text, block = checked('以下是本次通用初选。')
    assert block.data.outcome == 'verified'
    assert re.search(r'不了解|不知道|不清楚|尚不能.*了解', text)
    assert '习惯' in text or '喜好' in text
    assert len(block.data.recommendations) == 2


@pytest.mark.parametrize('summary', [
    NATIVE['content'].replace('我不了解', '我了解'),
    '我查询了你的历史购买记录，这次只按“周末短途出门、每件400元以内、不要香氛”做初选。',
    NATIVE['content'] + '这两件都保证静音护眼。',
    NATIVE['content'].replace('每件400元以内', '每件500元预算内'),
    NATIVE['content'].replace('每件400元以内', '每件500元以内'),
    NATIVE['content'] + '随行入耳耳机售价299元。',
    NATIVE['content'] + '帆布收纳包现货999件。',
    NATIVE['content'] + '随行入耳耳机续航999小时。',
])
def test_exclusion_projection_never_grants_habits_history_or_product_fact_authority(
    summary: str,
) -> None:
    text, block = checked(summary)
    assert block.data.outcome == 'verified', block.data.issues
    assert summary not in text and block.data.summary != summary
    assert block.data.issues
    assert [item.model_dump(mode='json') for item in block.data.recommendations] == NATIVE[
        'recommendations']
    assert all(item['reason'] in text for item in NATIVE['recommendations'])


@pytest.mark.asyncio
async def test_exact_initial_public_decisions_retain_summary_reasons_and_citations_in_two_steps(
) -> None:
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(INITIAL['request'])),
        ModelAnswer(content=INITIAL['native_answer']),
    )
    search = StubTool('search_products_filtered', output=copy.deepcopy(
        INITIAL['reconstructed_observation']['output']))
    write = StubTool('propose_cart_change')
    agent = runtime(provider, search, write, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    agent._tool_executor = ToolExecutor(
        ToolRegistry((search, write)), ToolExecutorOptions(0.5, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=INITIAL['message'],
        task_mode='shopping', tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.outcome == 'verified' and task.summary == NATIVE['content'], task.issues
    assert NATIVE['content'] in result.answer
    assert len(provider.requests) == 2 and len(search.calls) == 1 and not write.calls
    assert [item.model_dump(mode='json') for item in task.recommendations] == NATIVE[
        'recommendations']
    assert tuple(str(item.product_id) for block in result.presentation.blocks
        if isinstance(block, ProductSearchBlock) for item in block.data.items) == tuple(
            item['product_id'] for item in NATIVE['recommendations'])


KNOWN_PREFERENCE = ('我的具体喜好是短途出门喜欢用入耳式耳机听音乐，也喜欢用帆布包收纳小物。'
    '这次每件400元以内，不要香氛，给我两件通用初选。')
NO_PREFERENCE_KEYWORD = ('这次周末短途出门，要用入耳式耳机听音乐，并用帆布包收纳小物。'
    '每件400元以内，不要香氛，给我两件通用初选。')
GENERIC_SUMMARY = '这次只按“周末短途出门、每件400元以内、不要香氛”做了两件通用初选。'


@pytest.mark.asyncio
@pytest.mark.parametrize(('message', 'unknown'), [
    (KNOWN_PREFERENCE, False), (NO_PREFERENCE_KEYWORD, False), (INITIAL['message'], True),
])
async def test_fix_round1_runtime_known_preference_and_unknown_question_controls(
    message: str, unknown: bool,
) -> None:
    answer = copy.deepcopy(NATIVE)
    answer['content'] = GENERIC_SUMMARY
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(INITIAL['request'])),
        ModelAnswer(content=json.dumps(answer, ensure_ascii=False)),
    )
    search = StubTool('search_products_filtered', output=copy.deepcopy(
        INITIAL['reconstructed_observation']['output']))
    write = StubTool('propose_cart_change')
    agent = runtime(provider, search, write, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    agent._tool_executor = ToolExecutor(
        ToolRegistry((search, write)), ToolExecutorOptions(0.5, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=message,
        task_mode='shopping', tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.outcome == 'verified' and not task.issues
    assert task.summary == GENERIC_SUMMARY and GENERIC_SUMMARY in result.answer
    assert ('我还不了解你的具体喜好' in result.answer) is unknown
    assert [item.model_dump(mode='json') for item in task.recommendations] == NATIVE[
        'recommendations']
    assert [fact.model_dump(mode='json') for fact in task.facts] == OLD_TASK['facts']
    assert len(provider.requests) == 2 and len(search.calls) == 1 and not write.calls


@pytest.mark.parametrize(('history', 'unknown'), [
    (('我的具体喜好是入耳式耳机和帆布包。',), False),
    (('我不喜欢香氛，也喜欢用帆布包。',), False),
    (('我平时每天用入耳耳机听音乐。',), False),
    (('我朋友的具体喜好是入耳耳机和帆布包。',), True),
    (('如果我喜欢入耳耳机，就再考虑。',), True),
    (('你刚才说我喜欢入耳式耳机，但我没有确认。',), True),
    (('我没说过喜欢入耳式耳机，别把它当成我的喜好。',), True),
    (('这次要用于短途出门，每件400元以内。',), True),
])
def test_fix_round1_only_real_user_preference_sources_can_suppress_unknown_fallback(
    history: tuple[str, ...], unknown: bool,
) -> None:
    answer = copy.deepcopy(NATIVE)
    answer['content'] = GENERIC_SUMMARY
    text, block = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(INITIAL['reconstructed_observation']),),
        intent='recommend', constraints=OLD_TASK['constraints'],
        preference_fields=tuple(OLD_TASK['preference_fields']),
        user_message=INITIAL['message'], user_history=history,
        requested_count=2, count_mode='specified')
    assert block.data.outcome == 'verified' and not block.data.issues
    assert ('我还不了解你的具体喜好' in text) is unknown
    assert block.data.summary == GENERIC_SUMMARY
    assert [item.model_dump(mode='json') for item in block.data.recommendations] == NATIVE[
        'recommendations']
    assert [fact.model_dump(mode='json') for fact in block.data.facts] == OLD_TASK['facts']


RETRACTED_PREFERENCE = '我说过“我的具体喜好是入耳式耳机”，但那只是举例，不是真的。'


@pytest.mark.asyncio
@pytest.mark.parametrize(('prior', 'unknown'), [
    (RETRACTED_PREFERENCE, True),
    ('我的具体喜好是入耳式耳机。', False),
], ids=['withdrawn_quotation', 'real_self_report'])
async def test_fix_round2_runtime_same_source_withdrawal_and_real_self_report(
    prior: str, unknown: bool,
) -> None:
    from ecommerce_agent.agent.models.contracts import AssistantMessage, UserMessage

    answer = copy.deepcopy(NATIVE)
    answer['content'] = GENERIC_SUMMARY
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(INITIAL['request'])),
        ModelAnswer(content=json.dumps(answer, ensure_ascii=False)),
    )
    search = StubTool('search_products_filtered', output=copy.deepcopy(
        INITIAL['reconstructed_observation']['output']))
    write = StubTool('propose_cart_change')
    agent = runtime(provider, search, write, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    agent._tool_executor = ToolExecutor(
        ToolRegistry((search, write)), ToolExecutorOptions(0.5, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=INITIAL['message'],
        history=(UserMessage(content=prior), AssistantMessage(content='明白了。')),
        task_mode='shopping', tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.outcome == 'verified' and task.answer_origin == 'grounded' and not task.issues
    assert task.constraints == OLD_TASK['constraints']
    assert task.summary == GENERIC_SUMMARY and GENERIC_SUMMARY in result.answer
    assert [item.model_dump(mode='json') for item in task.recommendations] == NATIVE[
        'recommendations']
    assert [fact.model_dump(mode='json') for fact in task.facts] == OLD_TASK['facts']
    assert all(item['reason'] in result.answer for item in NATIVE['recommendations'])
    assert tuple(str(item.product_id) for block in result.presentation.blocks
        if isinstance(block, ProductSearchBlock) for item in block.data.items) == tuple(
            item['product_id'] for item in NATIVE['recommendations'])
    assert len(provider.requests) == 2 and len(search.calls) == 1 and not write.calls
    assert ('我还不了解你的具体喜好' in result.answer) is unknown


@pytest.mark.parametrize(('prior', 'unknown'), [
    ('我说过「我的具体喜好是入耳式耳机」，但那只是举例，不是真的。', True),
    ('我说过“我的具体喜好是入耳式耳机”。', False),
    ('我喜欢帆布包，' + RETRACTED_PREFERENCE, False),
    ('我平常会用入耳耳机听音乐。' + RETRACTED_PREFERENCE, False),
    (RETRACTED_PREFERENCE.rstrip('。') + '，我喜欢帆布包。', False),
    (RETRACTED_PREFERENCE + '我平常会用入耳耳机听音乐。', False),
], ids=['withdrawn_corner_quote', 'affirmed_quotation', 'independent_preference_before',
        'independent_activity_before', 'real_new_preference_after', 'real_new_activity_after'])
def test_fix_round2_withdraw_only_the_denied_quote_keep_independent_evidence(
    prior: str, unknown: bool,
) -> None:
    answer = copy.deepcopy(NATIVE)
    answer['content'] = GENERIC_SUMMARY
    text, block = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(INITIAL['reconstructed_observation']),),
        intent='recommend', constraints=OLD_TASK['constraints'],
        preference_fields=tuple(OLD_TASK['preference_fields']),
        user_message=INITIAL['message'], user_history=(prior,),
        requested_count=2, count_mode='specified')
    assert block.data.outcome == 'verified' and block.data.answer_origin == 'grounded'
    assert not block.data.issues and block.data.constraints == OLD_TASK['constraints']
    assert block.data.summary == GENERIC_SUMMARY and GENERIC_SUMMARY in text
    assert [item.model_dump(mode='json') for item in block.data.recommendations] == NATIVE[
        'recommendations']
    assert [fact.model_dump(mode='json') for fact in block.data.facts] == OLD_TASK['facts']
    assert all(item['reason'] in text for item in NATIVE['recommendations'])
    assert ('我还不了解你的具体喜好' in text) is unknown
