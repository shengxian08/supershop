from typing import Literal

MAX_USER_CHARACTERS = 8_000
MAX_USER_BYTES = 32_000
MAX_ASSISTANT_BYTES = 32_768
MAX_HISTORY_PAIRS = 10
MAX_HISTORY_BYTES = 131_072

type CompletedTextPair = tuple[str, str]


def clean_conversation_text(content: str, *, role: Literal["user", "assistant"]) -> str:
    """Keep visible text only; this is not credential redaction or HTML rendering."""
    if not isinstance(content, str) or role not in ("user", "assistant"):
        raise ValueError("Invalid conversation content.")
    if any(0xD800 <= ord(character) <= 0xDFFF for character in content):
        raise ValueError("Invalid conversation content.")
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    normalized = "".join(
        character
        for character in normalized
        if character in ("\n", "\t") or (ord(character) >= 32 and not 127 <= ord(character) <= 159)
    )
    limit = MAX_USER_BYTES if role == "user" else MAX_ASSISTANT_BYTES
    if (
        not normalized.strip()
        or len(normalized.encode("utf-8")) > limit
        or (role == "user" and len(normalized) > MAX_USER_CHARACTERS)
    ):
        raise ValueError("Invalid conversation content.")
    return normalized


def recent_completed_pairs(
    pairs: tuple[CompletedTextPair, ...],
) -> tuple[tuple[CompletedTextPair, ...], bool]:
    """Select a suffix of whole completed pairs within both history budgets."""
    selected: list[CompletedTextPair] = []
    total_bytes = 0
    for user_text, assistant_text in reversed(pairs[-MAX_HISTORY_PAIRS:]):
        pair = (
            clean_conversation_text(user_text, role="user"),
            clean_conversation_text(assistant_text, role="assistant"),
        )
        pair_bytes = sum(len(text.encode("utf-8")) for text in pair)
        if total_bytes + pair_bytes > MAX_HISTORY_BYTES:
            break
        total_bytes += pair_bytes
        selected.append(pair)
    return tuple(reversed(selected)), len(selected) < len(pairs)
