"""Same V57-R2 attribution boundary with ordinary punctuation separators."""
# ruff: noqa: RUF001
import pytest

from tests.agent.runtime.test_daily_category_scope_v57 import decision, request


@pytest.mark.parametrize(('message', 'quote', 'category', 'accepted'), [
    ('同事说，“之前想看数码产品，但现在想挑日用品。”',
     '但现在想挑日用品', 'daily', False),
    ('同事说,"之前想看数码产品，但现在想挑日用品。"',
     '但现在想挑日用品', 'daily', False),
    ('同事说， \n “之前想看数码产品，但现在想挑日用品。”',
     '但现在想挑日用品', 'daily', False),
    ('同事说，“之前想看数码产品，但现在想挑日用品。”我想挑家居用品。',
     '我想挑家居用品', 'home', True),
])
def test_speaker_to_quote_gap_only_changes_punctuation_not_ownership(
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
