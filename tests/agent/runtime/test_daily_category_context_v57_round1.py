"""Bounded V57-R1 review contrasts; no new model or business calls."""
# ruff: noqa: RUF001
import pytest

from tests.agent.runtime.test_daily_category_scope_v57 import decision, request


@pytest.mark.parametrize(('message', 'quote', 'category', 'accepted'), [
    ('以前我偏好数码产品，这次帮我挑日用品。', '这次帮我挑日用品', 'daily', True),
    ('以前我偏好数码产品，帮我挑日用品。', '帮我挑日用品', 'daily', True),
    ('同事说他想买数码产品，我想挑日用品。', '我想挑日用品', 'daily', True),
    ('给同事买日用品。', '给同事买日用品', 'daily', True),
    ('如果按以前的习惯我会买数码产品，但这回帮我挑日用品。',
     '但这回帮我挑日用品', 'daily', True),
    ('同事说，帮我挑日用品。', '帮我挑日用品', 'daily', False),
    ('上次说过，帮我挑日用品。', '帮我挑日用品', 'daily', False),
    ('如果以后搬家，帮我挑家居用品。', '帮我挑家居用品', 'home', False),
    ('不是给同事买日用品。', '给同事买日用品', 'daily', False),
    ('我想日常办公用。', '日常办公用', 'daily', False),
])
def test_current_category_scope_is_separate_from_completed_prior_context(
    message: str, quote: str, category: str, accepted: bool,
) -> None:
    current = decision(message)
    before = current._decision_state()
    if accepted:
        prepared = current.prepare(request(category, quote))
        assert prepared.arguments['category'] == category
        assert current.constraints == {'category': category}
        assert current.semantic_confirmed and current.intent == 'recommend'
    else:
        with pytest.raises(ValueError, match='category'):
            current.prepare(request(category, quote))
        assert current._decision_state() == before
