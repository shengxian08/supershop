"""Public V45 negative-need failure and property-scoped safety controls."""
import copy
import json
from pathlib import Path

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.task_models import TaskOutcome
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object

FIXTURE = json.loads((Path(__file__).parent
                     / 'fixtures/v45_public_negative_requirement_and_retention.json')
                    .read_text(encoding='utf-8'))
CORRECTED = json.loads([e['content'] for e in FIXTURE['public_events']
                       if e['kind'] == 'answer'][-1])
PUBLIC_RECOMMENDATION = next(r for r in CORRECTED['recommendations']
                             if '不需要主动降噪' in r['reason'])


def _verify(reason: str, noise: bool | None = False) -> tuple[str, TaskOutcome]:
    product = copy.deepcopy(FIXTURE['catalog'][PUBLIC_RECOMMENDATION['product_id']])
    product['specifications']['noise_cancelling'] = noise
    recommendation = copy.deepcopy(PUBLIC_RECOMMENDATION)
    recommendation['reason'] = reason
    if noise is None:
        recommendation['fact_refs'] = [ref for ref in recommendation['fact_refs']
                                       if not ref['path'].endswith('.noise_cancelling')]
    observed = ToolSuccess(
        tool_call_id=recommendation['fact_refs'][0]['tool_call_id'],
        tool_name='search_products_filtered',
        output=to_json_object({'items': [product], 'has_more': False}),
    )
    text, checked = verify_shopping_answer(json.dumps({
        'outcome': 'answer', 'content': '以下供你参考。',
        'recommendations': [recommendation],
    }, ensure_ascii=False), (observed,), intent='recommend',
        constraints={'currency': 'CNY', 'max_price_minor': 40000, 'use_case': 'office'},
        preference_fields=('use_case',), requested_count=1)
    return text, checked.data


def test_exact_public_corrected_reason_keeps_its_supported_recommendation() -> None:
    reason = PUBLIC_RECOMMENDATION['reason']
    text, data = _verify(reason)
    assert data.outcome == 'verified', data.issues
    assert len(data.recommendations) == 1
    assert data.recommendations[0].reason == reason and reason in text
    assert str(data.recommendations[0].product_id) == PUBLIC_RECOMMENDATION['product_id']
    assert data.free_text_support == 'unverified'


@pytest.mark.parametrize(('reason', 'noise'), [
    ('不需要主动降噪。', False),
    ('不需要主动降噪。', True),
    ('不需要主动降噪。', None),
    ('无需降噪。', False),
    ('不要求主动降噪功能。', None),
    ('不需要主动降噪的场景可考虑这款售价249元重量210克。', False),
    ('不需要主动降噪功能标注为不支持。', False),
    ('不需要主动降噪功能标注为支持。', True),
])
def test_negated_need_is_not_a_product_capability_assertion(
    reason: str, noise: bool | None,
) -> None:
    text, data = _verify(reason, noise)
    assert data.outcome == 'verified', data.issues
    assert data.recommendations[0].reason == reason and reason in text


@pytest.mark.parametrize(('reason', 'noise'), [
    ('不需要主动降噪功能标注为支持。', False),
    ('不需要主动降噪功能标注为不支持。', True),
    ('不需要主动降噪功能标注为不支持。', None),
    ('不需要支持主动降噪。', False),
    ('不需要主动降噪但这款支持主动降噪。', False),
    ('不需要主动降噪的场景可考虑这款售价248元。', False),
    ('不需要主动降噪的场景可考虑这款重量209克。', False),
    ('不是不需要主动降噪。', False),
    ('并非无需主动降噪。', True),
    ('不不要求主动降噪。', None),
    ('不需要主动降噪也能完全隔绝所有噪音。', False),
    ('不需要主动降噪也保证隔音。', False),
    ('不需要主动降噪也防水。', False),
    ('需要主动降噪可选这款。', False),
])
def test_negated_need_cannot_hide_other_unsupported_claims(
    reason: str, noise: bool | None,
) -> None:
    _text, data = _verify(reason, noise)
    assert data.outcome == 'unknown' and not data.recommendations
