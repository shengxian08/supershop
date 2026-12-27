"""Actual user sources and unknown assessments must survive structured answer checks."""
# ruff: noqa: RUF001
import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ModelAnswer,
    ModelToolCall,
    UserMessage,
)
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_empty_output_recovery import _previous, _why
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE_PATH = Path(__file__).parent / 'fixtures/v39_public_user_source_and_comparison.json'
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))


@pytest.mark.parametrize(('message', 'allowed'), [
    ('我主要用来办公。', False), ('我不在家办公，我在公司。', False),
    ('不要假定我在家办公。', False), ('同事在家办公，我主要办公。', False),
    ('比如在家办公的人呢？我主要用来办公。', False),
    ('我没说过我在家办公。', False),
    ('你刚才说我在家办公，我并没这么说。', False),
    ('我什么时候说过我在家办公？', False), ('在家办公只是举例。', False),
    ('我在家阅读，商品主要用于办公。', False),
    ('我不会在家办公，我主要用来办公。', False),
    ('我在家办公的话，有哪些办公用品？', False),
    ('我在家办公。', True), ('我主要居家办公。', True),
])
def test_user_location_must_come_from_an_unambiguous_user_statement(
    message: str, allowed: bool,
) -> None:
    case = FIXTURE['office']
    answer = json.loads(case['content'])
    answer.pop('dialogue')
    text, checked = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(case['observation']),), intent='recommend',
        constraints={'use_case': 'office'}, preference_fields=('use_case',),
        user_message=message, requested_count=3)
    assert ('在家办公' in text) is allowed and checked.data.outcome == 'verified'


@pytest.mark.parametrize(('history', 'message', 'allowed'), [
    (('我在家办公。',), '预算取消。', True),
    (('我在家办公。',), '现在不在家办公了。', False),
    (('我在家办公。',), '我改在办公室办公。', False),
    (('我主要在公司办公。',), '预算取消。', False),
])
def test_only_user_history_can_support_a_location_and_later_corrections_take_effect(
    history: tuple[str, ...], message: str, allowed: bool,
) -> None:
    case = FIXTURE['office']
    answer = json.loads(case['content'])
    answer.pop('dialogue')
    text, checked = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(case['observation']),), intent='recommend',
        constraints={'use_case': 'office'}, preference_fields=('use_case',),
        user_message=message, user_history=history, requested_count=3)
    assert ('在家办公' in text) is allowed and checked.data.outcome == 'verified'


@pytest.mark.parametrize(('reason', 'allowed'), [
    ('你在家办公，这款公开介绍面向桌面工作与书写。', False),
    ('如果你在家办公，这款公开介绍面向桌面工作与书写。', True),
    ('你每天需要打字，这款公开介绍面向桌面工作与书写。', False),
    ('若你每天需要打字，这款公开介绍面向桌面工作与书写。', True),
    ('你如果在家办公，这款公开介绍面向桌面工作与书写。', True),
    ('你要是在家办公，这款公开介绍面向桌面工作与书写。', True),
    ('你在家办公的话，这款公开介绍面向桌面工作与书写。', True),
])
def test_attributed_per_item_facts_need_sources_but_conditional_advice_is_allowed(
    reason: str, allowed: bool,
) -> None:
    case = FIXTURE['office']
    answer = json.loads(case['content'])
    answer.pop('dialogue')
    answer['content'] = '以下按办公用途说明。'
    answer['recommendations'][0]['reason'] = reason
    _text, checked = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(case['observation']),), intent='recommend',
        constraints={'use_case': 'office'}, preference_fields=('use_case',),
        user_message=case['message'], requested_count=3)
    assert (checked.data.outcome == 'verified') is allowed


@pytest.mark.parametrize(('message', 'allowed'), [
    ('我不会在家办公，我主要用于办公。', True),
    ('我在家办公。', False), ('我主要用于办公。', False),
])
def test_a_negative_personal_statement_also_needs_matching_user_evidence(
    message: str, allowed: bool,
) -> None:
    case = FIXTURE['office']
    answer = json.loads(case['content'])
    answer.pop('dialogue')
    answer['content'] = '你不会在家办公，这里按办公用途给出三个选择。'
    text, checked = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(case['observation']),), intent='recommend',
        constraints={'use_case': 'office'}, preference_fields=('use_case',),
        user_message=message, requested_count=3)
    assert ('你不会在家办公' in text) is allowed and checked.data.outcome == 'verified'


def test_exact_office_answer_cannot_turn_an_assistant_suggestion_into_a_user_location() -> None:
    case = FIXTURE['office']
    answer = json.loads(case['content'])
    answer.pop('dialogue')
    text, checked = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        (ToolSuccess.model_validate(case['observation']),), intent='recommend',
        constraints={'use_case': 'office'}, preference_fields=('use_case',),
        user_message=case['message'], previous=Presentation.model_validate(case['previous']),
        requested_count=3)
    assert '在家办公' not in text and checked.data.outcome == 'verified'
    assert [str(item.product_id) for item in checked.data.recommendations] == [
        item['product_id'] for item in answer['recommendations']]
    assert all(item['reason'] in text for item in answer['recommendations'])


def test_exact_valid_comparison_with_missing_assessment_data_needs_no_correction() -> None:
    case = FIXTURE['comparison']
    previous = Presentation.model_validate(case['previous'])
    saved = next(block.data for block in previous.blocks if isinstance(block, TaskOutcomeBlock))
    answer = json.loads(case['content'])
    text, checked = verify_shopping_comparison(case['content'],
        (ToolSuccess.model_validate(case['observed_reconstructed']),),
        constraints=saved.constraints, preference_fields=saved.preference_fields,
        user_message=case['message'], requests=(ToolCallRequest.model_validate(case['request']),),
        structured_response_requested=True)
    assert checked.data.answer_origin == 'grounded' and not checked.data.issues
    assert all(item['reason'] in text for item in answer['comparison']['groups'][0]['items'])


@pytest.mark.asyncio
@pytest.mark.parametrize('user_known_home', [False, True])
async def test_actual_runtime_uses_only_user_messages_in_both_verification_phases(
    user_known_home: bool,
) -> None:
    case = FIXTURE['office']
    tool = StubTool('search_products_filtered',
                    output=cast(dict[str, ToolJsonValue], case['observation']['output']))
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(case['request'])),
        ModelAnswer(content=case['content']))
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32_768)
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65_536))
    history = (UserMessage(content='我在家办公。' if user_known_home else case['user_history'][0]),
               AssistantMessage(content=case['assistant_history'][0]))
    result = await agent.run(run_id=RUN_ID, user_message=case['message'], history=history,
        task_mode='shopping', tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert ('在家办公' in result.answer) is user_known_home
    assert result.model_steps == 2 and result.tool_calls == 1 and len(tool.calls) == 1


def test_unsupported_personal_overview_does_not_erase_valid_historical_per_item_reasons() -> None:
    root = json.loads(_why())
    root.pop('dialogue')
    root['content'] = '按你在家办公的情况说明上次选择。'
    previous = _previous()
    saved = next(block.data for block in previous.blocks if isinstance(block, TaskOutcomeBlock))
    text, checked = verify_shopping_answer(json.dumps(root, ensure_ascii=False), (),
        intent='explain_recommendation', constraints=saved.constraints, previous=previous,
        user_message='解释上次选择。', user_history=('我主要用于办公。',),
        structured_explanation_requested=True)
    assert '在家办公' not in text and not checked.data.issues
    assert [item.reason for item in checked.data.recommendations] == [
        item['reason'] for item in root['recommendations']]


@pytest.mark.parametrize('claim', [
    '麦克风通话表现尚无公开评测数据，但保证通话清晰。',
    '重量999克；麦克风通话表现尚无公开评测数据。',
    '重量与续航未知；麦克风通话表现尚无公开评测数据。',
    '支持降噪；麦克风通话表现尚无公开评测数据。',
])
def test_unknown_measurements_cannot_hide_wrong_numbers_known_specs_or_guarantees(
    claim: str,
) -> None:
    case = FIXTURE['comparison']
    previous = Presentation.model_validate(case['previous'])
    saved = next(block.data for block in previous.blocks if isinstance(block, TaskOutcomeBlock))
    root = json.loads(case['content'])
    root['comparison']['groups'][0]['items'][0]['reason'] = claim
    _, checked = verify_shopping_comparison(json.dumps(root, ensure_ascii=False),
        (ToolSuccess.model_validate(case['observed_reconstructed']),),
        constraints=saved.constraints, preference_fields=saved.preference_fields,
        requests=(ToolCallRequest.model_validate(case['request']),),
        structured_response_requested=True)
    assert checked.data.issues and checked.data.comparison_details is None
