import socket
from collections.abc import Awaitable, Callable
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
)


@pytest.mark.parametrize(
    "method", ["begin", "finish", "get", "list", "sessions", "turns", "interrupt", "prune"]
)
@pytest.mark.asyncio
async def test_connection_refusal_is_always_a_safe_storage_unavailable_error(method: str) -> None:
    # A bound, non-listening socket reserves a closed port without racing another
    # process; a long enough driver timeout exposes refusal instead of timeout.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
        engine = create_async_engine(
            f"postgresql+asyncpg://private-user:private-password@127.0.0.1:{port}/private-db",
            connect_args={"timeout": 3},
        )
        owner = SessionOwner(uuid4(), uuid4(), "private-subject")
        store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
        operations: dict[str, Callable[[], Awaitable[object]]] = {
            "begin": lambda: store.begin_run(
                BeginRunCommand(
                    owner,
                    uuid4(),
                    uuid4(),
                    uuid4(),
                    None,
                    "a" * 64,
                )
            ),
            "finish": lambda: store.finish_run(
                owner,
                FinishRunCommand(
                    uuid4(),
                    RunStatus.SUCCEEDED,
                    1,
                    0,
                    user_text="private user",
                    assistant_text="private answer",
                ),
            ),
            "get": lambda: store.get_session(owner, uuid4()),
            "list": lambda: store.list_runs(owner, uuid4()),
            "sessions": lambda: store.list_sessions(owner),
            "turns": lambda: store.list_turns(owner, uuid4()),
            "interrupt": store.interrupt_expired_runs,
            "prune": store.prune_expired_sessions,
        }
        try:
            with pytest.raises(SessionStoreError) as captured:
                await operations[method]()
            assert captured.value.code is SessionStoreErrorCode.STORAGE_UNAVAILABLE
            assert captured.value.__context__ is None and captured.value.__cause__ is None
            assert "private" not in str(captured.value)
        finally:
            await engine.dispose()
