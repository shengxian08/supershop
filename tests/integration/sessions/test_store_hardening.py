import asyncio
from dataclasses import replace
from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import (
    ExistingRun,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
    StartedRun,
)
from tests.integration.sessions.test_session_store import command, seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def success(
    run_id: UUID, user: str = "private prompt", answer: str = "private answer"
) -> FinishRunCommand:
    return FinishRunCommand(
        run_id, RunStatus.SUCCEEDED, 1, 0, user_text=user, assistant_text=answer
    )


async def test_lock_wait_past_database_deadline_cannot_commit_success(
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
    try:
        started = await store.begin_run(command(owner))
        async with engine.begin() as connection:
            deadline = cast(
                datetime,
                await connection.scalar(
                    text(
                        "UPDATE agent_runs SET "
                        "execution_deadline_at=clock_timestamp()+interval '300 milliseconds' "
                        "WHERE id=:id RETURNING execution_deadline_at"
                    ),
                    {"id": started.run.run_id},
                ),
            )
        async with engine.connect() as holder:
            transaction = await holder.begin()
            holder_pid = await holder.scalar(text("SELECT pg_backend_pid()"))
            await holder.execute(
                text("SELECT id FROM agent_sessions WHERE id=:id FOR UPDATE"),
                {"id": started.run.session_id},
            )
            task = asyncio.create_task(store.finish_run(owner, success(started.run.run_id)))
            try:
                async with asyncio.timeout(3), engine.connect() as observer:
                    while True:
                        blocked = await observer.scalar(
                            text(
                                "SELECT EXISTS(SELECT 1 FROM pg_stat_activity "
                                "WHERE :pid=ANY(pg_blocking_pids(pid)))"
                            ),
                            {"pid": holder_pid},
                        )
                        current = cast(
                            datetime, await observer.scalar(text("SELECT clock_timestamp()"))
                        )
                        if blocked and current > deadline:
                            break
            finally:
                await transaction.rollback()
                result = await asyncio.wait_for(task, timeout=5)
        assert result.status is RunStatus.INTERRUPTED
        assert result.completed_at is not None and result.completed_at >= deadline
        assert (await store.get_session(owner, started.run.session_id)).history == ()
    finally:
        await engine.dispose()


async def test_real_unique_violation_rolls_back_pair_and_drops_sensitive_exception_context(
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
    try:
        started = await store.begin_run(command(owner))
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO conversation_turns"
                    "(tenant_id,id,session_id,run_id,role,content,sequence_no,created_at) "
                    "VALUES(:t,:id,:s,:r,'user','existing',1,clock_timestamp())"
                ),
                {
                    "t": owner.tenant_id,
                    "id": uuid4(),
                    "s": started.run.session_id,
                    "r": started.run.run_id,
                },
            )
        with pytest.raises(SessionStoreError) as captured:
            await store.finish_run(owner, success(started.run.run_id))
        assert captured.value.code is SessionStoreErrorCode.STORAGE_UNAVAILABLE
        assert captured.value.__context__ is None and captured.value.__cause__ is None
        async with engine.connect() as connection:
            count = await connection.scalar(
                text("SELECT count(*) FROM conversation_turns WHERE run_id=:id"),
                {"id": started.run.run_id},
            )
        assert count == 1
        assert (await store.list_runs(owner, started.run.session_id)).runs[
            0
        ].status is RunStatus.RUNNING
    finally:
        await engine.dispose()


@pytest.mark.parametrize("mismatch", ["tenant", "customer", "subject"])
async def test_all_actor_scoped_methods_hide_foreign_session_and_run(
    migrated_postgres_url: str,
    mismatch: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    foreign = await seed_owner(migrated_postgres_url)
    other = {
        "tenant": foreign,
        "customer": replace(owner, customer_id=foreign.customer_id),
        "subject": replace(owner, subject="foreign-subject"),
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
        async with engine.begin() as connection:
            await connection.execute(
                text("INSERT INTO customers(tenant_id,id) VALUES(:t,:c)"),
                {"t": owner.tenant_id, "c": foreign.customer_id},
            )
        started = await store.begin_run(command(owner))
        for action in (
            lambda: store.get_session(other, started.run.session_id),
            lambda: store.list_runs(other, started.run.session_id),
            lambda: store.begin_run(command(other, session_id=started.run.session_id)),
            lambda: store.finish_run(other, success(started.run.run_id)),
        ):
            with pytest.raises(SessionStoreError) as captured:
                await action()
            assert captured.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        assert (await store.list_runs(owner, started.run.session_id)).runs[
            0
        ].status is RunStatus.RUNNING
    finally:
        await engine.dispose()


@pytest.mark.parametrize("closed", [False, True])
async def test_session_limit_or_closed_status_does_not_break_existing_request_replay(
    migrated_postgres_url: str,
    closed: bool,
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
        original = command(owner)
        started = await store.begin_run(original)
        await store.finish_run(owner, success(started.run.run_id))
        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE agent_sessions SET version=1000,status=:status WHERE id=:id"),
                {"status": "closed" if closed else "active", "id": started.run.session_id},
            )
        replay = await store.begin_run(original)
        assert isinstance(replay, ExistingRun) and replay.answer == "private answer"
        with pytest.raises(SessionStoreError) as captured:
            await store.begin_run(command(owner, session_id=started.run.session_id))
        assert captured.value.code is (
            SessionStoreErrorCode.SESSION_CLOSED
            if closed
            else SessionStoreErrorCode.SESSION_LIMIT_REACHED
        )
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "rounds,user,answer,expected",
    [
        (13, "small user", "small answer", 10),
        (3, "😀" * 8000, "x" * 32768, 2),
    ],
    ids=["ten-pair-limit", "128k-byte-limit"],
)
async def test_database_history_keeps_whole_recent_pairs_with_row_and_byte_bounds(
    migrated_postgres_url: str,
    rounds: int,
    user: str,
    answer: str,
    expected: int,
) -> None:
    owner: SessionOwner = await seed_owner(migrated_postgres_url)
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
    session_id = None
    completed_pairs: list[tuple[str, str]] = []
    try:
        for index in range(rounds):
            started = await store.begin_run(command(owner, session_id=session_id))
            session_id = started.run.session_id
            marked_user, marked_answer = f"{index:02}" + user[2:], f"{index:02}" + answer[2:]
            completed_pairs.append((marked_user, marked_answer))
            await store.finish_run(owner, success(started.run.run_id, marked_user, marked_answer))
        assert session_id is not None
        view = await store.get_session(owner, session_id)
        assert view.version == rounds and view.history_truncated
        assert len(view.history) == expected
        assert view.history == tuple(completed_pairs[-expected:])
        assert sum(len(pair[0].encode()) + len(pair[1].encode()) for pair in view.history) <= 131072
        continuation = await store.begin_run(command(owner, session_id=session_id))
        assert isinstance(continuation, StartedRun)
        assert continuation.history == view.history
    finally:
        await engine.dispose()
