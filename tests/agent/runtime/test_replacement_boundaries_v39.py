"""Punctuation does not change a verified identity relation or erase a failure caveat."""
# ruff: noqa: RUF001
import json
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.agent.runtime.shopping_explanations import explanation_overview
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolSuccess

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v38_public_replacement_punctuation.json')
                      .read_text(encoding='utf-8'))
SWAP = FIXTURE['replacement']
PREVIOUS = Presentation.model_validate(SWAP['previous'])
SAVED = next(block.data for block in PREVIOUS.blocks if isinstance(block, TaskOutcomeBlock))
OBSERVATIONS = tuple(ToolSuccess.model_validate(row) for row in SWAP['observations'])


def replacement_answer() -> dict[str, Any]:
    root = json.loads(SWAP['content'])
    assert isinstance(root, dict)
    root.pop('dialogue')
    return root


def revision(root: dict[str, Any]) -> Any:
    return verify_shopping_answer(json.dumps(root, ensure_ascii=False), OBSERVATIONS,
        intent='revise_recommendation', constraints=SAVED.constraints,
        preference_fields=SAVED.preference_fields, previous=PREVIOUS,
        user_message=SWAP['message'], requested_count=3)


def test_exact_public_replacement_is_verified_and_preserves_model_selection_and_reason() -> None:
    root = replacement_answer()
    text, checked = revision(root)
    assert checked.data.outcome == 'verified' and not checked.data.issues
    assert [str(item.product_id) for item in checked.data.recommendations] == [
        item['product_id'] for item in root['recommendations']]
    assert all(item['reason'] in text for item in root['recommendations'])
    assert checked.data.recommendations[0].product_id == SAVED.recommendations[0].product_id
    assert checked.data.recommendations[2].product_id == SAVED.recommendations[2].product_id


@pytest.mark.parametrize('relation', [
    '可用这款替代原来的台灯：', '可用这款替代原来的台灯:',
    '将台灯换成帆布收纳包：', '将台灯换成帆布收纳包:',
])
def test_colon_closes_only_the_validated_old_to_new_identity_relation(relation: str) -> None:
    root = replacement_answer()
    reason = ('如果想把桌面零碎小物归拢携带，' + relation
              + '公开介绍为装下随身小物的帆布包，售价119元；尺寸与内部隔层尚未提供。')
    root['recommendations'][1]['reason'] = reason
    text, checked = revision(root)
    assert checked.data.outcome == 'verified' and not checked.data.issues and reason in text


@pytest.mark.parametrize('claim', [
    '不要将台灯换成帆布收纳包：公开介绍为装下随身小物。',
    '可用这款替代原来的台灯：售价189元。',
    '可用这款替代原来的台灯：保证静音。',
    '可用这款替代原来的键盘：公开介绍为装下随身小物。',
    '将键盘换成帆布收纳包:公开介绍为装下随身小物。',
    '将台灯换成帆布收纳包:公开介绍为柔和光线陪伴阅读。',
])
def test_punctuation_does_not_grant_wrong_old_identity_or_old_fact_authority(claim: str) -> None:
    root = replacement_answer()
    root['recommendations'][1]['reason'] = claim
    _, checked = revision(root)
    assert checked.data.outcome == 'unknown' and checked.data.issues


@pytest.mark.parametrize('change', ['reorder', 'keep_replaced'])
def test_old_and_new_position_invariants_still_apply(change: str) -> None:
    root = replacement_answer()
    if change == 'reorder':
        root['recommendations'] = [root['recommendations'][i] for i in (2, 1, 0)]
    else:
        root['recommendations'][1] = SAVED.recommendations[1].model_dump(mode='json')
    _, checked = revision(root)
    assert checked.data.outcome == 'unknown' and checked.data.issues


def test_exact_corrected_explanation_retains_the_unconfirmed_replacement_caveat() -> None:
    case = FIXTURE['explanation']
    root = json.loads(case['contents'][-1])
    root.pop('dialogue')
    text, checked = verify_shopping_answer(json.dumps(root, ensure_ascii=False), (),
        intent='explain_recommendation', constraints=SAVED.constraints,
        preference_fields=SAVED.preference_fields, previous=PREVIOUS,
        user_message=case['message'], structured_explanation_requested=True)
    assert checked.data.answer_origin == 'grounded' and not checked.data.issues
    assert '第二件的替换还没确认' in text.split('\n\n')[0]
    assert [item.product_id for item in checked.data.recommendations] == [
        item.product_id for item in SAVED.recommendations]


@pytest.mark.parametrize(('overview', 'unrelated'), [
    ('第二件替换还没确认，因此先讲台灯，再讲其余。', '先讲'),
    ('第二件替换还没确认。现在按相反顺序说明。', '相反顺序'),
    ('第二件替换还没确认，但已经把台灯换成帆布收纳包。', '已经把'),
    ('第二件替换还没确认，1. 台灯理由。', '1.'),
])
def test_pending_caveat_cannot_authorize_other_claims_in_the_same_overview(
    overview: str, unrelated: str,
) -> None:
    case = FIXTURE['explanation']
    root = json.loads(case['contents'][-1])
    root.pop('dialogue')
    root['content'] = overview
    text, checked = verify_shopping_answer(json.dumps(root, ensure_ascii=False), (),
        intent='explain_recommendation', constraints=SAVED.constraints, previous=PREVIOUS,
        user_message=case['message'], structured_explanation_requested=True)
    intro = text.split('\n\n')[0]
    assert '第二件替换还没确认' in intro and unrelated not in intro
    assert [item.product_id for item in checked.data.recommendations] == [
        item.product_id for item in SAVED.recommendations]
    assert [item.reason for item in checked.data.recommendations] == [
        item['reason'] for item in root['recommendations']]


@pytest.mark.parametrize('overview', [
    '先解释第二件，再解释第一件。', '先解释第二件。',
    '第二件替换还没确认，第一件已经换好了。', '2. 台灯理由。',
    '第九十九件的替换还没确认。', '第零件的替换还没确认。',
    '第二件替换还没确认，以下仍指键盘。',
])
def test_preserving_one_status_reference_cannot_create_a_new_explanation_order(
    overview: str,
) -> None:
    labels = ('键盘', '台灯', '支架')
    assert explanation_overview(overview, labels, labels) is None
