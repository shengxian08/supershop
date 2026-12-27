"""Bounded, versioned read positions. Cursors never grant access to an owner."""

import base64
import binascii
import json
import re
from datetime import UTC, datetime
from uuid import UUID

MAX_PAGE_PAIRS = 50
MAX_PAGE_TEXT_BYTES = 131_072
MAX_CURSOR_CHARACTERS = 256
_BASE64URL = re.compile(r"[A-Za-z0-9_-]{1,256}\Z")


def validate_page_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_PAIRS:
        raise ValueError("Invalid pagination")


def _encode(payload: dict[str, object]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode(cursor: str, *, kind: str, fields: set[str]) -> dict[str, object]:
    if isinstance(cursor, str) and _BASE64URL.fullmatch(cursor):
        try:
            raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            value = json.loads(raw)
            if (
                isinstance(value, dict)
                and set(value) == fields
                and type(value["v"]) is int
                and value["v"] == 1
                and value["kind"] == kind
                and _encode(value) == cursor
            ):
                return value
        except (ValueError, UnicodeError, binascii.Error):
            pass
    raise ValueError("Invalid pagination")


def encode_session_cursor(last_activity_at: datetime, session_id: UUID) -> str:
    if not isinstance(last_activity_at, datetime) or last_activity_at.tzinfo is None:
        raise ValueError("Invalid pagination")
    if not isinstance(session_id, UUID):
        raise ValueError("Invalid pagination")
    return _encode(
        {
            "v": 1,
            "kind": "sessions",
            "id": str(session_id),
            "at": last_activity_at.astimezone(UTC).isoformat(timespec="microseconds"),
        }
    )


def decode_session_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    value = _decode(cursor, kind="sessions", fields={"v", "kind", "id", "at"})
    try:
        if isinstance(value["at"], str) and isinstance(value["id"], str):
            at, session_id = datetime.fromisoformat(value["at"]), UUID(value["id"])
            if at.tzinfo is not None and encode_session_cursor(at, session_id) == cursor:
                return at, session_id
    except (ValueError, OverflowError):
        pass
    raise ValueError("Invalid pagination")


def encode_turn_cursor(session_id: UUID, sequence: int) -> str:
    if not isinstance(session_id, UUID) or type(sequence) is not int or not 1 <= sequence <= 1000:
        raise ValueError("Invalid pagination")
    return _encode({"v": 1, "kind": "turns", "id": str(session_id), "sequence": sequence})


def decode_turn_cursor(cursor: str | None, session_id: UUID) -> int | None:
    if cursor is None:
        return None
    value = _decode(cursor, kind="turns", fields={"v", "kind", "id", "sequence"})
    sequence = value["sequence"]
    if type(sequence) is int and 1 <= sequence <= 1000 and value["id"] == str(session_id):
        return sequence
    raise ValueError("Invalid pagination")
