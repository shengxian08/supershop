import pytest

from ecommerce_agent.sessions.content import clean_conversation_text, recent_completed_pairs


def test_plain_conversation_text_is_preserved_and_controls_are_removed() -> None:
    assert clean_conversation_text("耳机价格是多少\n请列出\t三款", role="user") == (
        "耳机价格是多少\n请列出\t三款"
    )
    assert clean_conversation_text("a\x00b\r\nc\rd\x1b\x7f\x85", role="assistant") == "ab\nc\nd"


@pytest.mark.parametrize("text", ["", " \x00\r\n", "x" * 8_001, "private-\ud800"])
def test_invalid_user_content_has_fixed_payload_free_error(text: str) -> None:
    with pytest.raises(ValueError, match="Invalid conversation content") as caught:
        clean_conversation_text(text, role="user")
    assert "private-" not in str(caught.value)
    assert caught.value.__context__ is None


def test_storage_text_limits_count_utf8_and_allow_exact_boundaries() -> None:
    assert clean_conversation_text("😀" * 8_000, role="user") == "😀" * 8_000
    assert clean_conversation_text("😀" * 8_192, role="assistant") == "😀" * 8_192
    with pytest.raises(ValueError):
        clean_conversation_text("😀" * 8_193, role="assistant")


def test_context_retains_recent_complete_pairs_and_reports_truncation() -> None:
    pairs = tuple((f"question {index}", f"answer {index}") for index in range(12))
    selected, truncated = recent_completed_pairs(pairs)
    assert selected == pairs[2:]
    assert truncated is True
    assert recent_completed_pairs(()) == ((), False)


def test_context_byte_budget_discards_whole_old_pairs() -> None:
    pair = ("😀" * 8_000, "😀" * 8_192)
    selected, truncated = recent_completed_pairs((pair, pair, ("latest", "answer")))
    assert selected == (pair, pair, ("latest", "answer"))
    assert truncated is False
    selected, truncated = recent_completed_pairs((pair, pair, pair))
    assert selected == (pair, pair)
    assert truncated is True
