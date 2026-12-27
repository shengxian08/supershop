import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import QueuePool

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import FailureCategory, FinishRunCommand, RunStatus
from tests.agent.application.test_persistent_service import RecordingRunner, RecordingStore
from tests.api.test_app import AlwaysReadyProbe
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_session_keyset_equal_activity_is_complete_descending_and_prompt_free(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(
            owner_concurrency=100,
            tenant_concurrency=100,
            owner_requests_per_minute=1000,
            tenant_requests_per_minute=1000,
            owner_daily_tokens=1_000_000_000,
            tenant_daily_tokens=1_000_000_000,
        ),
    )
    ids = []
    try:
        for _ in range(5):
            started = await store.begin_run(command(owner))
            ids.append(started.run.session_id)
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_sessions SET last_activity_at=:at,updated_at=:at "
                    "WHERE tenant_id=:t"
                ),
                {"at": datetime(2030, 1, 1, tzinfo=UTC), "t": owner.tenant_id},
            )
        found: list[UUID] = []
        cursor = None
        while True:
            page = await store.list_sessions(owner, limit=2, cursor=cursor)
            assert cast(QueuePool, engine.pool).checkedout() == 0
            found.extend(item.session_id for item in page.sessions)
            assert all(not hasattr(item, "history") for item in page.sessions)
            if not page.has_more:
                assert page.next_cursor is None
                break
            assert page.next_cursor and page.next_cursor != cursor
            cursor = page.next_cursor
        assert found == sorted(ids, reverse=True)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("limit", ["1", "00001"])
async def test_real_database_api_pages_have_exact_safe_fields_and_complete_pair_order(
    migrated_postgres_url: str,
    limit: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(
            owner_concurrency=100,
            tenant_concurrency=100,
            owner_requests_per_minute=1000,
            tenant_requests_per_minute=1000,
            owner_daily_tokens=1_000_000_000,
            tenant_daily_tokens=1_000_000_000,
        ),
    )
    try:
        started = await store.begin_run(command(owner))
        await store.finish_run(owner, success(started.run.run_id, "question one", "answer one"))
        second = await store.begin_run(command(owner, session_id=started.run.session_id))
        await store.finish_run(owner, success(second.run.run_id, "question two", "answer two"))
        runner = RecordingRunner(RecordingStore())
        app = create_http_app(app_name="successful-pages")
        install_api_dependencies(
            app,
            ApiDependencies(
                AgentChatService(runner),
                StaticActorResolver(
                    ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
                ),
                AlwaysReadyProbe(),
                persistent_chat_service=PersistentAgentChatService(runner, store),
            ),
        )
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            listed = await client.get("/agent/sessions", params={"limit": limit})
            assert listed.status_code == 200
            body = listed.json()
            assert set(body) == {"sessions", "has_more", "next_cursor"}
            assert len(body["sessions"]) == 1 and body["has_more"] is False
            assert body["next_cursor"] is None
            item = body["sessions"][0]
            assert set(item) == {
                "session_id",
                "status",
                "created_at",
                "updated_at",
                "last_activity_at",
                "version",
                "title",
            }
            assert item["session_id"] == str(started.run.session_id) and item["version"] == 2
            assert item["title"] == "question one"
            assert "question two" not in listed.text and "answer" not in listed.text
            page = await client.get(
                f"/agent/sessions/{started.run.session_id}/turns", params={"limit": 1}
            )
            assert page.status_code == 200
            assert page.headers["cache-control"] == listed.headers["cache-control"] == "no-store"
            first = page.json()
            assert set(first) == {"turns", "has_more", "next_cursor"}
            assert first["has_more"] is True and first["next_cursor"]
            turn = first["turns"][0]
            assert set(turn) == {"run_id", "completed_at", "messages", "presentation"}
            assert turn["run_id"] == str(started.run.run_id) and turn["completed_at"]
            assert turn["messages"] == [
                {"role": "user", "content": "question one"},
                {"role": "assistant", "content": "answer one"},
            ]
            last = await client.get(
                f"/agent/sessions/{started.run.session_id}/turns",
                params={"cursor": first["next_cursor"]},
            )
            assert last.json()["turns"][0]["run_id"] == str(second.run.run_id)
            assert last.json()["turns"][0]["messages"] == [
                {"role": "user", "content": "question two"},
                {"role": "assistant", "content": "answer two"},
            ]
            assert last.json()["has_more"] is False and last.json()["next_cursor"] is None
        assert runner.calls == []
    finally:
        await engine.dispose()


@pytest.mark.parametrize("mismatch", ["tenant", "customer", "subject"])
async def test_page_queries_enforce_owner_triple_even_with_foreign_valid_cursor(
    migrated_postgres_url: str,
    mismatch: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    foreign = {
        "tenant": replace(owner, tenant_id=uuid4()),
        "customer": replace(owner, customer_id=uuid4()),
        "subject": replace(owner, subject="foreign"),
    }[mismatch]
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(
            owner_concurrency=100,
            tenant_concurrency=100,
            owner_requests_per_minute=1000,
            tenant_requests_per_minute=1000,
            owner_daily_tokens=1_000_000_000,
            tenant_daily_tokens=1_000_000_000,
        ),
    )
    try:
        session_id = None
        for index in range(2):
            started = await store.begin_run(command(owner, session_id=session_id))
            session_id = started.run.session_id
            await store.finish_run(owner, success(started.run.run_id, f"private {index}", "answer"))
        assert session_id is not None
        cursor = (await store.list_turns(owner, session_id, limit=1)).next_cursor
        assert cursor is not None
        assert (await store.list_sessions(foreign)).sessions == ()
        for target in (session_id, uuid4()):
            with pytest.raises(SessionStoreError) as captured:
                await store.list_turns(
                    foreign, target, cursor=cursor if target == session_id else None
                )
            assert captured.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        runner = RecordingRunner(RecordingStore())
        app = create_http_app(app_name="owner-pages")
        install_api_dependencies(
            app,
            ApiDependencies(
                AgentChatService(runner),
                StaticActorResolver(
                    ActorContext(foreign.tenant_id, foreign.customer_id, foreign.subject)
                ),
                AlwaysReadyProbe(),
                persistent_chat_service=PersistentAgentChatService(runner, store),
            ),
        )
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            listed = await client.get("/agent/sessions")
            assert listed.json() == {"sessions": [], "has_more": False, "next_cursor": None}
            denied = await client.get(
                f"/agent/sessions/{session_id}/turns", params={"cursor": cursor}
            )
            missing = await client.get(f"/agent/sessions/{uuid4()}/turns")
            assert denied.status_code == missing.status_code == 404
            assert denied.json()["error"] == missing.json()["error"]
            assert denied.headers["cache-control"] == "no-store"
        assert runner.calls == []
        assert cast(QueuePool, engine.pool).checkedout() == 0
    finally:
        await engine.dispose()


async def test_turns_page_all_complete_successes_in_sequence_and_old_history_stays_recent(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(
            owner_concurrency=100,
            tenant_concurrency=100,
            owner_requests_per_minute=1000,
            tenant_requests_per_minute=1000,
            owner_daily_tokens=1_000_000_000,
            tenant_daily_tokens=1_000_000_000,
        ),
    )
    expected = []
    session_id = None
    try:
        for index in range(16):
            started = await store.begin_run(command(owner, session_id=session_id))
            session_id = started.run.session_id
            if index in (3, 7):
                status = RunStatus.FAILED if index == 3 else RunStatus.INTERRUPTED
                category = (
                    FailureCategory.INTERNAL_ERROR if index == 3 else FailureCategory.INTERRUPTED
                )
                await store.finish_run(
                    owner, FinishRunCommand(started.run.run_id, status, 0, 0, category)
                )
                # Corrupt synthetic fixtures deliberately: even a full text pair on a
                # non-success run must not become public conversation history.
                async with engine.begin() as connection:
                    for role, sequence in (("user", index * 2 + 1), ("assistant", index * 2 + 2)):
                        await connection.execute(
                            text(
                                "INSERT INTO conversation_turns "
                                "(tenant_id,id,session_id,run_id,role,content,"
                                "sequence_no,created_at) VALUES(:t,:id,:s,:r,:role,"
                                "'must stay hidden',:seq,clock_timestamp())"
                            ),
                            {
                                "t": owner.tenant_id,
                                "id": uuid4(),
                                "s": session_id,
                                "r": started.run.run_id,
                                "role": role,
                                "seq": sequence,
                            },
                        )
            else:
                pair = (f"question {index}", f"answer {index}")
                finished = await store.finish_run(owner, success(started.run.run_id, *pair))
                expected.append((finished.run_id, finished.completed_at, pair))
        assert session_id is not None
        old = await store.get_session(owner, session_id)
        assert old.history_truncated and old.history == tuple(item[2] for item in expected[-10:])
        # A corrupted incomplete succeeded round is skipped; RUNNING is never exposed.
        incomplete = await store.begin_run(command(owner, session_id=session_id))
        await store.finish_run(owner, success(incomplete.run.run_id))
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM conversation_turns WHERE run_id=:r AND role='assistant'"),
                {"r": incomplete.run.run_id},
            )
        await store.begin_run(command(owner, session_id=session_id))
        found: list[tuple[UUID, datetime, tuple[str, str]]] = []
        cursor = None
        while True:
            page = await store.list_turns(owner, session_id, limit=4, cursor=cursor)
            found.extend((item.run_id, item.completed_at, item.messages) for item in page.turns)
            assert cast(QueuePool, engine.pool).checkedout() == 0
            if not page.has_more:
                assert page.next_cursor is None
                break
            assert page.next_cursor and page.next_cursor != cursor
            cursor = page.next_cursor
        assert found == expected
        assert (await store.list_runs(owner, session_id, limit=4)).next_offset == 4
    finally:
        await engine.dispose()


@pytest.mark.parametrize("method", ["sessions", "turns"])
async def test_cancelled_page_read_releases_connection_without_swallowing_cancellation(
    migrated_postgres_url: str,
    method: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url, pool_size=3, max_overflow=0)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(
            owner_concurrency=100,
            tenant_concurrency=100,
            owner_requests_per_minute=1000,
            tenant_requests_per_minute=1000,
            owner_daily_tokens=1_000_000_000,
            tenant_daily_tokens=1_000_000_000,
        ),
    )
    try:
        started = await store.begin_run(command(owner))
        async with engine.begin() as holder, engine.connect() as observer:
            holder_pid = await holder.scalar(text("SELECT pg_backend_pid()"))
            await holder.execute(text("LOCK TABLE agent_sessions IN ACCESS EXCLUSIVE MODE"))
            # Prime the observer's transaction snapshot before the new reader's
            # backend exists, making stale pg_stat_activity polling deterministic.
            await observer.execute(text("SELECT count(*) FROM pg_stat_activity"))
            task = asyncio.create_task(
                store.list_sessions(owner)
                if method == "sessions"
                else store.list_turns(owner, started.run.session_id)
            )
            try:
                async with asyncio.timeout(3):
                    while not await observer.scalar(
                        text(
                            "SELECT EXISTS(SELECT 1 FROM pg_stat_activity "
                            "WHERE :pid=ANY(pg_blocking_pids(pid)))"
                        ),
                        {"pid": holder_pid},
                    ):
                        # Backend activity is cached within the observer's
                        # transaction; discard it before observing a new reader.
                        await observer.execute(text("SELECT pg_stat_clear_snapshot()"))
                        await asyncio.sleep(0.01)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert cast(QueuePool, engine.pool).checkedout() == 2
        assert cast(QueuePool, engine.pool).checkedout() == 0
        assert (await store.list_sessions(owner)).sessions[0].session_id == started.run.session_id
    finally:
        await engine.dispose()


@pytest.mark.parametrize("overflow", [0, 1])
async def test_turn_page_byte_budget_exact_boundary_and_next_complete_pair(
    migrated_postgres_url: str,
    overflow: int,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(
            owner_concurrency=100,
            tenant_concurrency=100,
            owner_requests_per_minute=1000,
            tenant_requests_per_minute=1000,
            owner_daily_tokens=1_000_000_000,
            tenant_daily_tokens=1_000_000_000,
        ),
    )
    pairs = [("😀" * 8000, "x" * 32768)] * 2 + [("z", "y" * (1535 + overflow))]
    session_id = None
    try:
        for pair in pairs:
            started = await store.begin_run(command(owner, session_id=session_id))
            session_id = started.run.session_id
            await store.finish_run(owner, success(started.run.run_id, *pair))
        assert session_id is not None
        page = await store.list_turns(owner, session_id, limit=50)
        expected = pairs[:2] if overflow else pairs
        assert [turn.messages for turn in page.turns] == expected
        assert sum(len(value.encode()) for turn in page.turns for value in turn.messages) <= 131072
        assert page.has_more is bool(overflow)
        if overflow:
            assert page.next_cursor is not None
            last = await store.list_turns(owner, session_id, cursor=page.next_cursor)
            assert [turn.messages for turn in last.turns] == pairs[2:]
            assert not last.has_more and last.next_cursor is None
    finally:
        await engine.dispose()


@pytest.mark.parametrize("method", ["sessions", "turns"])
async def test_page_database_timeout_is_safe_503_and_returns_connection(
    migrated_postgres_url: str,
    method: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url, pool_size=2, max_overflow=0)
    store = PostgresSessionStore(
        build_session_factory(engine), run_timeout_seconds=30, transaction_timeout_seconds=0.05
    )
    try:
        started = await store.begin_run(command(owner))
        runner = RecordingRunner(RecordingStore())
        app = create_http_app(app_name="page-timeout")
        install_api_dependencies(
            app,
            ApiDependencies(
                AgentChatService(runner),
                StaticActorResolver(
                    ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
                ),
                AlwaysReadyProbe(),
                persistent_chat_service=PersistentAgentChatService(runner, store),
            ),
        )
        async with engine.begin() as holder:
            await holder.execute(text("LOCK TABLE agent_sessions IN ACCESS EXCLUSIVE MODE"))
            with pytest.raises(SessionStoreError) as captured:
                if method == "sessions":
                    await asyncio.wait_for(store.list_sessions(owner), 2)
                else:
                    await asyncio.wait_for(store.list_turns(owner, started.run.session_id), 2)
            assert captured.value.code is SessionStoreErrorCode.STORAGE_UNAVAILABLE
            assert captured.value.__cause__ is None and captured.value.__context__ is None
            assert cast(QueuePool, engine.pool).checkedout() == 1
            path = (
                "/agent/sessions"
                if method == "sessions"
                else f"/agent/sessions/{started.run.session_id}/turns"
            )
            async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
                response = await client.get(path)
                assert response.status_code == 503
                assert response.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
                assert response.headers["cache-control"] == "no-store"
                assert "SELECT" not in response.text and owner.subject not in response.text
        assert cast(QueuePool, engine.pool).checkedout() == 0
        assert (await store.list_sessions(owner)).sessions[0].session_id == started.run.session_id
    finally:
        await engine.dispose()
