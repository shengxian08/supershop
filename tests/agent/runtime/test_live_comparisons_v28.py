# ruff: noqa: RUF001
"""V27 public comparisons: names, qualified absences and unambiguous references."""
import json
from pathlib import Path

import pytest

from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object

FIXTURES = json.loads((Path(__file__).parent / 'fixtures/v27_visible_comparisons.json')
                     .read_text(encoding='utf-8'))


def verify(
    case: int, response: int, *, text: str | None = None,
) -> tuple[str, tuple[str, TaskOutcomeBlock]]:
    row = FIXTURES[case]
    request = ToolCallRequest.model_validate(row['request'])
    observation = ToolSuccess(tool_call_id=request.tool_call_id, tool_name=request.name,
        output=to_json_object({'items':row['products'],'has_more':False}))
    payload = json.loads(row['responses'][response])
    payload.pop('dialogue', None)
    if text is not None:
        payload['content'] = text
    return payload['content'], verify_shopping_comparison(
        json.dumps(payload,ensure_ascii=False), (observation,), requests=(request,),
        constraints=row['constraints'], preference_fields=tuple(row['preference_fields']),
    )


@pytest.mark.parametrize('case,response', [(0,0),(1,1)])
def test_public_grounded_comparison_keeps_natural_answer(case: int, response: int) -> None:
    expected, (text, block) = verify(case,response)
    assert text == expected
    assert block.data.answer_origin == 'grounded' and not block.data.issues


@pytest.mark.parametrize('extra', [
    '桌面机械键盘比无线充电支架更贵。',
    '价格上桌面机械键盘高于无线充电支架。',
    '无线充电支架价格低于桌面机械键盘。',
    '无线充电支架的兼容机型也未给出。',
])
def test_explicit_relative_prices_and_local_absences(extra: str) -> None:
    payload = json.loads(FIXTURES[0]['responses'][0])
    expected, (text, block) = verify(0,0,text=payload['content']+extra)
    assert text == expected and not block.data.issues


@pytest.mark.parametrize('extra', [
    '桌面机械键盘比无线充电支架更便宜。',
    '价格上桌面机械键盘低于无线充电支架。',
    '无线充电支架价格高于桌面机械键盘。',
    '星河桌面机械键盘比无线充电支架更贵。',
    '桌面机械键盘Pro比无线充电支架更贵。',
    '重量上桌面机械键盘高于无线充电支架。',
    '桌面机械键盘并非比无线充电支架更贵。',
    '桌面机械键盘支持无线。',
    '无线充电支架兼容所有手机，兼容机型也未给出。',
])
def test_price_direction_identity_scope_and_unrelated_claims_stay_checked(extra: str) -> None:
    payload = json.loads(FIXTURES[0]['responses'][0])
    _, (_, block) = verify(0,0,text=payload['content']+extra)
    assert block.data.issues and block.data.answer_origin == 'fallback'


@pytest.mark.parametrize('extra', [
    '轻行头戴耳机（合成样品）比旅途头戴降噪耳机（合成样品）更重。',
    '旅途头戴降噪耳机（合成样品）比轻行头戴耳机（合成样品）续航更短。',
    '轻行头戴耳机（合成样品）。若你需要降噪，可考虑它。',
    '两款都可以比较。若你需要降噪，可考虑它。',
    '两款重量与续航也未给出。',
    '两款通话清晰，佩戴感受均未提供。',
])
def test_pronouns_do_not_bypass_capabilities_ambiguity_or_known_specs(extra: str) -> None:
    payload = json.loads(FIXTURES[1]['responses'][1])
    _, (_, block) = verify(1,1,text=payload['content']+extra)
    assert block.data.issues and block.data.answer_origin == 'fallback'
