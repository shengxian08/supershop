import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import import_module
from uuid import uuid4

import pytest


def token(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_cursor_round_trips_and_binds_turns_to_session_and_purpose() -> None:
    pagination = import_module("ecommerce_agent.sessions.pagination")
    session_id = uuid4()
    now = datetime.now(UTC)
    sessions = pagination.encode_session_cursor(now, session_id)
    turns = pagination.encode_turn_cursor(session_id, 1000)
    assert len(sessions) <= 256 and len(turns) <= 256
    assert pagination.decode_session_cursor(sessions) == (now, session_id)
    assert pagination.decode_turn_cursor(turns, session_id) == 1000
    actions: tuple[Callable[[], object], ...] = (
        lambda: pagination.decode_turn_cursor(turns, uuid4()),
        lambda: pagination.decode_session_cursor(turns),
        lambda: pagination.decode_turn_cursor(sessions, session_id),
    )
    for action in actions:
        with pytest.raises(ValueError, match=r"^Invalid pagination$"):
            action()


@pytest.mark.parametrize("limit", [True, False, 0, 51, -1, 1.0, "20", None])
def test_limit_domain_rejects_non_integer_or_out_of_bounds(limit: object) -> None:
    pagination = import_module("ecommerce_agent.sessions.pagination")
    with pytest.raises(ValueError, match=r"^Invalid pagination$"):
        pagination.validate_page_limit(limit)


@pytest.mark.parametrize("limit", [1, 20, 50])
def test_limit_domain_accepts_bounds(limit: int) -> None:
    import_module("ecommerce_agent.sessions.pagination").validate_page_limit(limit)


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "a" * 257,
        "private-secret!",
        "e30=",
        " e30",
        "_w",
        token([]),
        token({}),
        token({"v": 2, "kind": "sessions", "at": "2026-09-04T00:00:00+00:00", "id": str(uuid4())}),
        token(
            {"v": True, "kind": "sessions", "at": "2026-09-04T00:00:00+00:00", "id": str(uuid4())}
        ),
        token({"v": 1, "kind": "sessions", "at": "2026-09-04", "id": str(uuid4())}),
        token({"v": 1, "kind": "sessions", "at": "2026-09-04T00:00:00", "id": str(uuid4())}),
        token({"v": 1, "kind": "sessions", "at": 5, "id": str(uuid4())}),
        token({"v": 1, "kind": "sessions", "at": "2026-09-04T00:00:00+00:00", "id": "bad"}),
        token(
            {
                "v": 1,
                "kind": "sessions",
                "at": "2026-09-04T00:00:00+00:00",
                "id": str(uuid4()),
                "extra": 1,
            }
        ),
    ],
)
def test_session_cursor_rejects_malformed_and_noncanonical_payloads(cursor: str) -> None:
    pagination = import_module("ecommerce_agent.sessions.pagination")
    with pytest.raises(ValueError, match=r"^Invalid pagination$") as captured:
        pagination.decode_session_cursor(cursor)
    assert "private" not in str(captured.value)
    assert captured.value.__context__ is None


@pytest.mark.parametrize("sequence", [True, 0, -1, 1001, 1.0, "1", None])
def test_turn_cursor_rejects_non_integer_or_out_of_range_position(sequence: object) -> None:
    pagination = import_module("ecommerce_agent.sessions.pagination")
    session_id = uuid4()
    cursor = token({"v": 1, "kind": "turns", "id": str(session_id), "sequence": sequence})
    with pytest.raises(ValueError, match=r"^Invalid pagination$"):
        pagination.decode_turn_cursor(cursor, session_id)
