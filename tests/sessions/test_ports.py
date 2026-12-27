from ecommerce_agent.sessions.ports import SessionStore


def test_session_store_port_has_only_short_transaction_operations() -> None:
    expected: set[str] = {
        "get_request",
        "cancel_request",
        "update_progress",
        "begin_run",
        "finish_run",
        "get_session",
        "delete_session",
        "list_runs",
        "list_sessions",
        "list_turns",
        "interrupt_expired_runs",
        "prune_expired_sessions",
    }

    actual = {
        name
        for name, value in vars(SessionStore).items()
        if callable(value) and not name.startswith("_")
    }

    assert actual == expected
