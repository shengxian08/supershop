# ruff: noqa: RUF001
"""V28's one repair correctly used full delta subjects, then hit two prose guards."""
import json
from pathlib import Path

import pytest

from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object

ROW = json.loads((Path(__file__).parent/'fixtures/v28_headphone_comparison.json')
                 .read_text(encoding='utf-8'))
A = '轻行头戴耳机（合成样品）'
B = '旅途头戴降噪耳机（合成样品）'


def checked(text: str | None = None) -> tuple[str, tuple[str, TaskOutcomeBlock]]:
    request = ToolCallRequest.model_validate(ROW['request'])
    payload = json.loads(ROW['responses'][1])
    if text is not None:
        payload['content'] = text
    observation = ToolSuccess(tool_call_id=request.tool_call_id,tool_name=request.name,
        output=to_json_object({'items':ROW['products'],'has_more':False}))
    return payload['content'], verify_shopping_comparison(json.dumps(payload,ensure_ascii=False),
        (observation,),requests=(request,),constraints=ROW['constraints'])


def test_exact_public_repair_keeps_supported_tradeoffs_and_unknown_specs() -> None:
    expected, (text, block) = checked()
    assert text == expected and not block.data.issues and block.data.answer_origin == 'grounded'


def test_unknown_spec_list_keeps_its_local_scope() -> None:
    text = f'{A}与{B}均为头戴式。蓝牙版本、充电接口与麦克风规格尚未提供。'
    expected, (actual, block) = checked(text)
    assert actual == expected and not block.data.issues


def test_complete_bare_preference_alternatives_have_their_own_requirements() -> None:
    text = f'{A}与{B}均为头戴式。更看重降噪与续航可考虑{B}，想控制预算可考虑{A}。'
    expected, (actual, block) = checked(text)
    assert actual == expected and not block.data.issues


@pytest.mark.parametrize('claim', [
    f'若你需要降噪，可考虑{B}，想控制预算可考虑{A}。',
    f'如果需要降噪，若预算有限，可考虑{A}。',
    f'更看重降噪与续航可考虑{A}，想控制预算可考虑{B}。',
    '重量、充电接口与麦克风规格尚未提供。',
    '降噪功能、充电接口与麦克风规格尚未提供。',
    '支持蓝牙5.4，麦克风规格尚未提供。',
    '已通过安全认证和麦克风规格尚未提供。',
])
def test_local_absence_and_parallel_advice_do_not_exempt_unproven_claims(claim: str) -> None:
    _, (_, block) = checked(f'{A}与{B}均为头戴式。'+claim)
    assert block.data.issues and block.data.answer_origin == 'fallback'
