# ruff: noqa: RUF001
"""Full-boundary regressions confirmed by the independent V28 review."""
import json

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_live_comparisons_v28 import FIXTURES

A = '轻行头戴耳机（合成样品）'
B = '旅途头戴降噪耳机（合成样品）'


def checked(
    text: str, *, budget: int = 40000, first_name: str = A,
) -> tuple[str, TaskOutcomeBlock]:
    row = FIXTURES[1]
    request = ToolCallRequest.model_validate(row['request'])
    payload = json.loads(row['responses'][1])
    payload.pop('dialogue', None)
    payload['content'] = text
    products = json.loads(json.dumps(row['products']))
    products[0]['name'] = first_name
    for fact in payload['facts']:
        if fact['path'] == 'items.0.name':
            fact['value'] = first_name
    constraints: dict[str, JsonValue] = {**row['constraints'], 'max_price_minor':budget}
    observation = ToolSuccess(tool_call_id=request.tool_call_id,tool_name=request.name,
        output=to_json_object({'items':products,'has_more':False}))
    return verify_shopping_comparison(json.dumps(payload,ensure_ascii=False),
        (observation,), requests=(request,), constraints=constraints)


@pytest.mark.parametrize('claim', [
    f'{A}价格也更高。', f'{B}价格反而更低。', f'{A}续航也更长。',
    f'{A}全网价格也最低。', f'{A}配备{B}。',
    f'{B}价格并不更高。', f'{B}续航却更短。', f'{B}续航也不是更长。',
    '星河头戴耳机有现货。',
])
def test_adverbs_global_scope_and_predicates_cannot_evade_validation(claim: str) -> None:
    text = json.loads(FIXTURES[1]['responses'][1])['content']+claim
    _, block = checked(text)
    assert block.data.answer_origin == 'fallback' and block.data.issues


@pytest.mark.parametrize('claim', [
    f'{A}价格也更低。', f'{B}价格反而更高。', f'{B}续航也更长。',
    f'{B}比{A}续航更长。',
])
def test_grounded_adverb_relations_remain_valid(claim: str) -> None:
    text = json.loads(FIXTURES[1]['responses'][1])['content']+claim
    actual, block = checked(text)
    assert actual == text and not block.data.issues


@pytest.mark.parametrize('ordinal', ['第二款','第2款','第三十款','另一款'])
def test_ordinal_antecedent_cannot_reuse_earlier_eligible_product(ordinal: str) -> None:
    text = f'{A}249元，{B}349元。{A}有现货。{ordinal}也有现货。可考虑它。'
    _, block = checked(text,budget=30000)
    assert block.data.answer_origin == 'fallback' and block.data.issues


def test_ordinal_antecedent_can_select_the_eligible_second_product() -> None:
    text = f'{A}249元，{B}349元。{A}有现货。第二款也有现货。可考虑它。'
    actual, block = checked(text)
    assert actual == text and not block.data.issues


@pytest.mark.parametrize('second', ['它', A])
def test_completed_negative_need_does_not_suppress_next_positive_need(second: str) -> None:
    text = f'当前比较{A}与{B}。若你不需要降噪，可考虑{A}，若你需要降噪，也可考虑{second}。'
    _, block = checked(text)
    assert block.data.issues and block.data.answer_origin == 'fallback'


def test_relation_word_inside_exact_current_name_is_identity_text() -> None:
    name = '轻于羽头戴耳机'
    text = f'{name}售价249元；{B}售价349元。'
    actual, block = checked(text,first_name=name)
    assert actual == text and not block.data.issues
