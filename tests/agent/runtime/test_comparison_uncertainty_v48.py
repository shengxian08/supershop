"""Actual V47 replies must retain qualified advice without weakening fact checks."""
# ruff: noqa: RUF001
import json
from pathlib import Path

import pytest

from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.task_models import TaskOutcome
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v47_public_comparison_uncertainty.json')
                    .read_text(encoding='utf-8'))


def _verify(attempt: int = -1, reason: str | None = None) -> tuple[str, TaskOutcome]:
    answer = json.loads(FIXTURE['public_answers'][attempt])
    if reason is not None:
        answer['comparison']['groups'][0]['items'][1]['reason'] = reason
    request = dict(FIXTURE['tool_request'])
    request['arguments'] = {'product_ids': request['arguments']['product_ids']}
    observation = ToolSuccess.model_validate({
        'tool_call_id': request['tool_call_id'], 'tool_name': 'compare_products',
        'output': FIXTURE['reconstructed_output'],
    })
    text, block = verify_shopping_comparison(json.dumps(answer, ensure_ascii=False),
        (observation,), constraints=FIXTURE['constraints'], preference_fields=('use_case',),
        requests=(ToolCallRequest.model_validate(request),),
        user_message=FIXTURE['user_message'], structured_response_requested=True)
    return text, block.data


@pytest.mark.parametrize('attempt', [0, -1])
def test_both_actual_comparison_replies_retain_reasons_and_grounded_price_difference(
    attempt: int,
) -> None:
    original = json.loads(FIXTURE['public_answers'][attempt])
    text, task = _verify(attempt)
    assert task.comparison_details is not None, task.issues
    assert task.answer_origin == 'grounded' and task.outcome == 'verified'
    assert '260' in text
    assert tuple(str(item.product_id) for item in task.comparison_details.groups[0].items) == tuple(
        item['product_id'] for item in original['comparison']['groups'][0]['items'])
    for item in original['comparison']['groups'][0]['items']:
        assert item['reason'] in text


@pytest.mark.parametrize('reason', [
    '兼容性需自行确认。',
    '兼容性需要进一步核实。',
    '适配机型与充电功率需先核对。',
    '无线充电支架的兼容性需自行确认。',
    '如果你想整理工位，可以考虑这款：公开介绍为“为桌面留出清爽空间”。',
    '可以考虑这款:公开介绍为“为桌面留出清爽空间”。',
    '想整理桌面可以选择无线充电支架：其售价139元。',
])
def test_verification_qualifiers_and_colon_explanations_are_not_unsupported_guarantees(
    reason: str,
) -> None:
    text, task = _verify(reason=reason)
    assert task.comparison_details is not None, task.issues
    assert reason in text


@pytest.mark.parametrize('reason', [
    '已确认兼容性需自行确认。',
    '已验证兼容性需自行确认。',
    '已证明兼容性需自行确认。',
    '确定兼容性需自行确认。',
    '保证兼容性需自行确认。',
    '支持兼容性需自行确认。',
    '兼容性需自行确认，但保证兼容所有机型。',
    '兼容性需自行确认，售价138元。',
    '兼容性需自行确认，支持主动降噪。',
    '可以考虑这款：支持主动降噪。',
    '可以考虑这款：售价138元。',
    '可以考虑这款：另一款支持主动降噪。',
    '如果需要主动降噪，可以考虑这款：公开介绍为“为桌面留出清爽空间”。',
])
def test_qualifiers_and_colons_cannot_hide_unverified_facts_or_cross_product_claims(
    reason: str,
) -> None:
    _, task = _verify(reason=reason)
    assert task.comparison_details is None
    assert task.answer_origin == 'fallback'
