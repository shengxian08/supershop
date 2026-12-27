"""Public V46 budget-bound failure; fixtures use public card/catalog reconstruction."""
# ruff: noqa: RUF001
import copy
import json
import re
from pathlib import Path

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.runtime.shopping_answers import _money_supported, verify_shopping_answer
from ecommerce_agent.presentation.task_models import TaskOutcome
from ecommerce_agent.tools.contracts import ToolSuccess

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v46_public_budget_bound.json')
                    .read_text(encoding='utf-8'))
CORRECTED = json.loads([e['content'] for e in FIXTURE['public_events']
                       if e['kind'] == 'answer'][-1])
KEYBOARD_ID = CORRECTED['recommendations'][0]['product_id']


def _verify(
    reason: str | None = None, *, price_minor: int = 39900,
    product_currency: str = 'CNY', budget_minor: int = 40000,
    constraint_currency: str = 'CNY',
    attempt: int = -1,
) -> tuple[str, TaskOutcome]:
    answer = json.loads([e['content'] for e in FIXTURE['public_events']
                         if e['kind'] == 'answer'][attempt])
    # Runtime consumes this transport member before the answer verifier boundary.
    answer.pop('dialogue')
    reconstructed = copy.deepcopy(FIXTURE['observations_reconstructed'])
    for item in reconstructed[0]['output']['items']:
        if item['product_id'] == KEYBOARD_ID:
            item['price_minor'] = price_minor
            item['currency'] = product_currency
    if reason is not None:
        answer['content'] = '以下供你参考。'
        answer['recommendations'] = [answer['recommendations'][0]]
        answer['recommendations'][0]['reason'] = reason
    constraints = dict(FIXTURE['current_constraints'])
    constraints.update(max_price_minor=budget_minor, currency=constraint_currency)
    text, checked = verify_shopping_answer(json.dumps(answer, ensure_ascii=False),
        tuple(ToolSuccess.model_validate(row) for row in reconstructed),
        intent='recommend', constraints=constraints,
        preference_fields=tuple(FIXTURE['preference_fields']), user_message=FIXTURE['message'],
        requested_count=3 if reason is None else 1)
    return text, checked.data


@pytest.mark.parametrize('attempt', [0, -1])
def test_exact_public_answers_keep_all_three_native_choices(attempt: int) -> None:
    proposed = json.loads([e['content'] for e in FIXTURE['public_events']
                           if e['kind'] == 'answer'][attempt])
    text, data = _verify(attempt=attempt)
    assert data.outcome == 'verified', data.issues
    assert len(data.recommendations) == FIXTURE['requested_count'] == 3
    assert [str(r.product_id) for r in data.recommendations] == [
        r['product_id'] for r in proposed['recommendations']]
    assert [r.reason for r in data.recommendations] == [
        r['reason'] for r in proposed['recommendations']]
    assert all(r['reason'] in text for r in proposed['recommendations'])
    assert not data.issues and data.free_text_support == 'unverified'


@pytest.mark.parametrize('reason', [
    '399元在每件400元预算内。',
    '每件400元预算内，售价399元。',
    '售价399元，预算400元。',
    '你的预算上限为400元，售价399元。',
])
def test_budget_reference_and_real_price_are_checked_separately(reason: str) -> None:
    text, data = _verify(reason)
    assert data.outcome == 'verified', data.issues
    assert len(data.recommendations) == 1
    assert str(data.recommendations[0].product_id) == KEYBOARD_ID
    assert data.recommendations[0].reason == reason and reason in text


@pytest.mark.parametrize('reason', [
    '398元在每件400元预算内。',
    '399元在每件399元预算内。',
    '399元在每件500元预算内。',
    '399元在每件400元预算内售价398元。',
    '399元在每件400元预算内还收取1元。',
    '售价399元，预算500元。',
    '399元贴近每件399元上限。',
])
def test_budget_suffix_cannot_exempt_wrong_price_budget_or_another_amount(reason: str) -> None:
    _text, data = _verify(reason)
    assert data.outcome == 'unknown' and not data.recommendations


@pytest.mark.parametrize(('price_minor', 'product_currency', 'constraint_currency'), [
    (40100, 'CNY', 'CNY'),
    (39900, 'USD', 'CNY'),
    (39900, 'CNY', 'USD'),
])
def test_budget_inclusion_requires_matching_currencies_and_an_affordable_product(
    price_minor: int, product_currency: str, constraint_currency: str,
) -> None:
    reason = f'{price_minor // 100}元在每件400元预算内。'
    _text, data = _verify(reason, price_minor=price_minor,
                         product_currency=product_currency,
                         constraint_currency=constraint_currency)
    assert data.outcome == 'unknown' and not data.recommendations
    # Also isolate the suffix assertion so catalog eligibility cannot mask a
    # recognizer that validates only the budget value and ignores inclusion.
    amounts = list(re.finditer(r'(\d+)\s*(元)', reason))
    constraints: dict[str, JsonValue] = {
        'max_price_minor': 40000, 'currency': constraint_currency,
    }
    assert not _money_supported(reason, amounts[-1],
        {'price_minor': price_minor, 'currency': product_currency}, constraints)
