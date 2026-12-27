from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.sessions.models import ExistingRun
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success
from tests.sessions.test_presentation import product

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_snapshot_title_survive_replay_reload_and_stay_out_of_model_history(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        request = command(owner)
        started = await store.begin_run(request)
        snapshot = project_results((product(),))
        message = "  查询\n耳机 " + "中" * 45
        await store.finish_run(
            owner, replace(success(started.run.run_id, message, "回答"), presentation=snapshot)
        )
        fresh = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
        session = await fresh.get_session(owner, started.run.session_id)
        assert session.title == ("查询 耳机 " + "中" * 45)[:40] + "…"
        assert session.history == ((message, "回答"),)
        assert (await fresh.list_sessions(owner)).sessions[0].title == session.title
        turns = await fresh.list_turns(owner, started.run.session_id)
        assert turns.turns[0].presentation == snapshot
        replay = await fresh.begin_run(request)
        assert isinstance(replay, ExistingRun) and replay.presentation == snapshot
        second = await fresh.begin_run(command(owner, session_id=started.run.session_id))
        await fresh.finish_run(owner, success(second.run.run_id, "新问题", "新回答"))
        assert (await fresh.get_session(owner, started.run.session_id)).title == session.title
    finally:
        await engine.dispose()


async def test_snapshots_count_toward_page_budget_and_advance_cursor(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        session_id = None
        ids = []
        snapshot = project_results((product("a" * 30000),))
        for _ in range(3):
            started = await store.begin_run(command(owner, session_id=session_id))
            session_id = started.run.session_id
            ids.append(started.run.run_id)
            await store.finish_run(
                owner,
                replace(
                    success(started.run.run_id, "u" * 8000, "a" * 32768), presentation=snapshot
                ),
            )
        assert session_id is not None
        first = await store.list_turns(owner, session_id, limit=50)
        assert len(first.turns) == 1 and first.has_more and first.next_cursor
        second = await store.list_turns(owner, session_id, cursor=first.next_cursor)
        assert len(second.turns) == 1 and second.next_cursor != first.next_cursor
        third = await store.list_turns(owner, session_id, cursor=second.next_cursor)
        assert not third.has_more
        assert [p.turns[0].run_id for p in (first, second, third)] == ids
    finally:
        await engine.dispose()


async def test_snapshot_and_title_remain_scoped_to_owner(migrated_postgres_url: str) -> None:
    from uuid import uuid4

    from ecommerce_agent.sessions.errors import SessionStoreError

    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        started = await store.begin_run(command(owner))
        await store.finish_run(
            owner,
            replace(
                success(started.run.run_id, "private title", "answer"),
                presentation=project_results((product(),)),
            ),
        )
        for other in (
            replace(owner, tenant_id=uuid4()),
            replace(owner, customer_id=uuid4()),
            replace(owner, subject="other-subject"),
        ):
            assert not (await store.list_sessions(other)).sessions
            with pytest.raises(SessionStoreError):
                await store.list_turns(other, started.run.session_id)
            with pytest.raises(SessionStoreError):
                await store.get_session(other, started.run.session_id)
    finally:
        await engine.dispose()
