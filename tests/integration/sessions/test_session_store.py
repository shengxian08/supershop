import asyncio
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import QueuePool

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
    StartedRun,
)


async def seed_owner(database_url: str) -> SessionOwner:
    owner = SessionOwner(tenant_id=uuid4(), customer_id=uuid4(), subject="session-store-subject")
    values = {"tenant_id": owner.tenant_id, "customer_id": owner.customer_id}
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO tenants(id) VALUES (:tenant_id)"), values)
            await connection.execute(
                text("INSERT INTO customers(tenant_id, id) VALUES (:tenant_id, :customer_id)"),
                values,
            )
    finally:
        await engine.dispose()
    return owner


def command(
    owner: SessionOwner,
    *,
    session_id: object = None,
    request_id: object = None,
) -> BeginRunCommand:
    return BeginRunCommand(
        owner=owner,
        proposed_run_id=uuid4(),
        trace_id=uuid4(),
        client_request_id=request_id if request_id is not None else uuid4(),  # type: ignore[arg-type]
        session_id=session_id,  # type: ignore[arg-type]
        request_fingerprint="a" * 64,
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_store_commits_reservation_before_successful_turns_and_replays_answer(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        started = await store.begin_run(command(owner))
        assert cast(QueuePool, engine.pool).checkedout() == 0
        assert isinstance(started, StartedRun)
        assert started.history == ()

        completed = await store.finish_run(
            owner,
            FinishRunCommand(
                run_id=started.run.run_id,
                status=RunStatus.SUCCEEDED,
                model_step_count=1,
                tool_call_count=0,
                user_text="我的订单到哪里了?",
                assistant_text="订单正在运输中。",
            ),
        )
        assert cast(QueuePool, engine.pool).checkedout() == 0
        replay = await store.begin_run(
            command(
                owner,
                session_id=started.run.session_id,
                request_id=started.run.client_request_id,
            )
        )

        assert completed.status is RunStatus.SUCCEEDED
        assert replay.run.run_id == started.run.run_id
        assert getattr(replay, "answer", None) == "订单正在运输中。"
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_store_scopes_sessions_to_the_full_verified_owner(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    different_subject = SessionOwner(owner.tenant_id, owner.customer_id, "another-subject")
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        started = await store.begin_run(command(owner))
        with pytest.raises(SessionStoreError) as captured:
            await store.get_session(different_subject, started.run.session_id)

        assert captured.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_delete_session_removes_completed_history_and_hides_it_from_every_read(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        started = await store.begin_run(command(owner))
        assert isinstance(started, StartedRun)
        await store.finish_run(owner, FinishRunCommand(
            run_id=started.run.run_id, status=RunStatus.SUCCEEDED,
            model_step_count=1, tool_call_count=0, user_text="要删除的问题",
            assistant_text="要删除的回答",
        ))

        await store.delete_session(owner, started.run.session_id)

        assert (await store.list_sessions(owner)).sessions == ()
        with pytest.raises(SessionStoreError) as missing:
            await store.get_session(owner, started.run.session_id)
        assert missing.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        with pytest.raises(SessionStoreError) as missing_request:
            await store.get_request(owner, started.run.client_request_id)
        assert missing_request.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        with pytest.raises(SessionStoreError) as repeated:
            await store.delete_session(owner, started.run.session_id)
        assert repeated.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_delete_session_rejects_other_owner_and_running_request(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    other = SessionOwner(owner.tenant_id, owner.customer_id, "another-subject")
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        started = await store.begin_run(command(owner))
        assert isinstance(started, StartedRun)
        with pytest.raises(SessionStoreError) as foreign:
            await store.delete_session(other, started.run.session_id)
        assert foreign.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        with pytest.raises(SessionStoreError) as busy:
            await store.delete_session(owner, started.run.session_id)
        assert busy.value.code is SessionStoreErrorCode.SESSION_BUSY
        session = await store.get_session(owner, started.run.session_id)
        assert session.session_id == started.run.session_id
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("limit_field", ["owner_requests_per_minute", "owner_daily_tokens"])
async def test_deleting_session_does_not_reset_recent_model_limits(
    migrated_postgres_url: str, limit_field: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    limits = ResourceLimits(**{limit_field: 1}, reservation_tokens=1)
    store = PostgresSessionStore(
        build_session_factory(engine), run_timeout_seconds=30, limits=limits
    )
    try:
        started = await store.begin_run(command(owner))
        assert isinstance(started, StartedRun)
        await store.finish_run(owner, FinishRunCommand(
            run_id=started.run.run_id, status=RunStatus.SUCCEEDED,
            model_step_count=1, tool_call_count=0, user_text="要删除的问题",
            assistant_text="要删除的回答",
        ))
        await store.delete_session(owner, started.run.session_id)
        with pytest.raises(SessionStoreError) as limited:
            await store.begin_run(command(owner))
        assert limited.value.code is SessionStoreErrorCode.RESOURCE_LIMIT_REACHED
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_expired_running_run_is_interrupted_without_storing_failure_turns(
    migrated_postgres_url: str,
) -> None:
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        # Expiry scanning is global; isolate this exact-count case from earlier runs.
        async with engine.begin() as connection:
            await connection.execute(text("TRUNCATE agent_sessions CASCADE"))
        owner = await seed_owner(migrated_postgres_url)
        started = await store.begin_run(command(owner))
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_runs SET created_at = now() - interval '2 seconds', "
                    "started_at = now() - interval '2 seconds', "
                    "execution_deadline_at = now() - interval '1 second' "
                    "WHERE tenant_id = :tenant_id AND id = :run_id"
                ),
                {"tenant_id": owner.tenant_id, "run_id": started.run.run_id},
            )

        assert await store.interrupt_expired_runs() == 1
        page = await store.list_runs(owner, started.run.session_id)

        assert page.runs[0].status is RunStatus.INTERRUPTED
        assert (await store.get_session(owner, started.run.session_id)).history == ()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_same_client_request_is_arbitrated_by_database_under_concurrency(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    request_id = uuid4()
    gate = asyncio.Event()

    async def reserve() -> object:
        await gate.wait()
        try:
            return await store.begin_run(command(owner, request_id=request_id))
        except SessionStoreError as error:
            return error

    try:
        gate.set()
        first, second = await asyncio.gather(reserve(), reserve())

        outcomes = (first, second)
        assert sum(isinstance(item, StartedRun) for item in outcomes) == 1
        errors = [item for item in outcomes if isinstance(item, SessionStoreError)]
        assert len(errors) == 1
        assert errors[0].code is SessionStoreErrorCode.REQUEST_IN_PROGRESS
        assert errors[0].__cause__ is None
        assert errors[0].__context__ is None
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_duplicate_on_existing_session_reports_request_in_progress_not_session_busy(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    initial_request = await store.begin_run(command(owner))
    assert isinstance(initial_request, StartedRun)
    await store.finish_run(
        owner,
        FinishRunCommand(
            run_id=initial_request.run.run_id,
            status=RunStatus.SUCCEEDED,
            model_step_count=1,
            tool_call_count=0,
            user_text="first",
            assistant_text="first answer",
        ),
    )
    gate = asyncio.Event()
    duplicate_request_id = uuid4()

    async def reserve() -> object:
        await gate.wait()
        try:
            return await store.begin_run(
                command(
                    owner,
                    session_id=initial_request.run.session_id,
                    request_id=duplicate_request_id,
                )
            )
        except SessionStoreError as error:
            return error

    try:
        gate.set()
        results = await asyncio.gather(reserve(), reserve())

        errors = [result for result in results if isinstance(result, SessionStoreError)]
        assert len(errors) == 1
        assert errors[0].code is SessionStoreErrorCode.REQUEST_IN_PROGRESS
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_late_finisher_is_interrupted_and_cannot_write_turns(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        started = await store.begin_run(command(owner))
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_runs SET created_at = now() - interval '2 seconds', "
                    "started_at = now() - interval '2 seconds', "
                    "execution_deadline_at = now() - interval '1 second' "
                    "WHERE tenant_id = :tenant_id AND id = :run_id"
                ),
                {"tenant_id": owner.tenant_id, "run_id": started.run.run_id},
            )

        replacement = await store.begin_run(command(owner, session_id=started.run.session_id))
        assert isinstance(replacement, StartedRun)

        late = await store.finish_run(
            owner,
            FinishRunCommand(
                run_id=started.run.run_id,
                status=RunStatus.SUCCEEDED,
                model_step_count=1,
                tool_call_count=0,
                user_text="late question",
                assistant_text="late answer",
            ),
        )

        assert late.status is RunStatus.INTERRUPTED
        assert (await store.get_session(owner, started.run.session_id)).history == ()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pruning_deletes_only_old_sessions_without_running_runs(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        old = await store.begin_run(command(owner))
        assert isinstance(old, StartedRun)
        await store.finish_run(
            owner,
            FinishRunCommand(
                run_id=old.run.run_id,
                status=RunStatus.SUCCEEDED,
                model_step_count=1,
                tool_call_count=0,
                user_text="old",
                assistant_text="old answer",
            ),
        )
        active = await store.begin_run(command(owner))
        assert isinstance(active, StartedRun)
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_sessions SET created_at = now() - interval '31 days', "
                    "last_activity_at = now() - interval '31 days', "
                    "updated_at = now() - interval '31 days' "
                    "WHERE tenant_id = :tenant_id AND id = :session_id"
                ),
                {"tenant_id": owner.tenant_id, "session_id": old.run.session_id},
            )
            await connection.execute(
                text(
                    "UPDATE agent_sessions SET created_at = now() - interval '31 days', "
                    "last_activity_at = now() - interval '31 days', "
                    "updated_at = now() - interval '31 days' "
                    "WHERE tenant_id = :tenant_id AND id = :session_id"
                ),
                {"tenant_id": owner.tenant_id, "session_id": active.run.session_id},
            )

        assert await store.prune_expired_sessions(retention_days=30) == 1
        with pytest.raises(SessionStoreError) as captured:
            await store.get_session(owner, old.run.session_id)

        assert captured.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        active_runs = await store.list_runs(owner, active.run.session_id)
        assert active_runs.runs[0].status is RunStatus.RUNNING
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_database_driver_failure_has_no_raw_exception_chain() -> None:
    engine = create_async_engine(
        "postgresql+asyncpg://unreachable:unreachable@127.0.0.1:1/unreachable",
        connect_args={"timeout": 0.1},
    )
    owner = SessionOwner(uuid4(), uuid4(), "unreachable-subject")
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        with pytest.raises(SessionStoreError) as captured:
            await store.begin_run(command(owner))

        assert captured.value.code is SessionStoreErrorCode.STORAGE_UNAVAILABLE
        assert captured.value.__cause__ is None
        assert captured.value.__context__ is None
    finally:
        await engine.dispose()


def test_store_rejects_a_timeout_that_rounds_down_to_zero_milliseconds() -> None:
    engine = create_async_engine("postgresql+asyncpg://unused:unused@127.0.0.1:1/unused")
    try:
        with pytest.raises(ValueError, match="Invalid session store options"):
            PostgresSessionStore(
                build_session_factory(engine),
                run_timeout_seconds=30,
                transaction_timeout_seconds=0.0001,
            )
    finally:
        asyncio.run(engine.dispose())
