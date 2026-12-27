"""V57-R2 attributed quotation contrasts; every probe is an offline prepare."""
# ruff: noqa: RUF001
import pytest

from tests.agent.runtime.test_daily_category_scope_v57 import decision, request


@pytest.mark.parametrize(('message', 'quote', 'category', 'accepted'), [
    ('同事说：“之前想看数码产品，但现在想挑日用品。”',
     '但现在想挑日用品', 'daily', False),
    ('同事说："之前想看数码产品，但现在想挑日用品。"',
     '但现在想挑日用品', 'daily', False),
    ('同事说：“之前想看数码产品，但现在想挑日用品。”但现在想挑日用品。',
     '但现在想挑日用品', 'daily', True),
    ('同事说："想挑日用品"，我想挑家居用品。',
     '我想挑家居用品', 'home', True),
    ('给同事买“日用品”。', '日用品', 'daily', True),
    ('同事说：“想挑日用品”，我不想挑日用品。', '想挑日用品', 'daily', False),
])
def test_category_evidence_is_owned_by_current_user_outside_attributed_quotes(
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
