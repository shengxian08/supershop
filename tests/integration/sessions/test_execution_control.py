import asyncio

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.errors import SessionStoreError
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import FinishRunCommand, RunStatus
from tests.integration.sessions.test_session_store import command, seed_owner


@pytest.mark.integration
@pytest.mark.asyncio
async def test_parallel_stores_arbitrate_and_cancel_wins_commit(migrated_postgres_url: str) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    limits = ResourceLimits(tenant_concurrency=1, owner_concurrency=1)
    stores = [
        PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30, limits=limits)
        for _ in range(2)
    ]
    try:
        results = await asyncio.gather(
            *(store.begin_run(command(owner)) for store in stores), return_exceptions=True
        )
        assert sum(isinstance(item, SessionStoreError) for item in results) == 1
        started = next(item for item in results if not isinstance(item, BaseException))
        request_id = started.run.client_request_id
        cancelled = await stores[0].cancel_request(owner, request_id)
        assert cancelled.cancel_requested and cancelled.status is RunStatus.RUNNING
        final = await stores[1].finish_run(
            owner,
            FinishRunCommand(
                started.run.run_id, RunStatus.SUCCEEDED, 1, 0, user_text="q", assistant_text="a"
            ),
        )
        assert final.status is RunStatus.INTERRUPTED
        assert (await stores[0].get_session(owner, final.session_id)).history == ()
        assert (await stores[0].cancel_request(owner, request_id)).status is RunStatus.INTERRUPTED
        assert (await stores[0].begin_run(command(owner))).run.status is RunStatus.RUNNING
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "owner_concurrency",
        "tenant_requests_per_minute",
        "owner_requests_per_minute",
        "tenant_daily_tokens",
        "owner_daily_tokens",
    ],
)
async def test_admission_limits_and_owner_scope(migrated_postgres_url: str, kind: str) -> None:
    from dataclasses import replace

    from ecommerce_agent.sessions.models import FailureCategory

    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    limits = ResourceLimits(**{kind: 1}, reservation_tokens=1)
    store = PostgresSessionStore(
        build_session_factory(engine), run_timeout_seconds=30, limits=limits
    )
    try:
        first = await store.begin_run(command(owner))
        if kind != "owner_concurrency":
            await store.finish_run(
                owner,
                FinishRunCommand(
                    first.run.run_id, RunStatus.FAILED, 1, 0, FailureCategory.MODEL_PROVIDER_FAILED
                ),
            )
        for wrong in (
            replace(owner, subject="wrong"),
            replace(owner, customer_id=__import__("uuid").uuid4()),
            replace(owner, tenant_id=__import__("uuid").uuid4()),
        ):
            with pytest.raises(SessionStoreError) as error:
                await store.get_request(wrong, first.run.client_request_id)
            assert error.value.code.value == "SESSION_NOT_FOUND"
            with pytest.raises(SessionStoreError):
                await store.cancel_request(wrong, first.run.client_request_id)
        with pytest.raises(SessionStoreError) as error:
            scoped_owner = (
                replace(owner, subject="other-owner") if kind.startswith("tenant") else owner
            )
            await store.begin_run(command(scoped_owner))
        assert error.value.code.value == "RESOURCE_LIMIT_REACHED"
        if kind != "owner_concurrency":
            replay = await store.begin_run(command(owner, request_id=first.run.client_request_id))
            assert replay.run.run_id == first.run.run_id
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_usage_settlement_and_expired_capacity(migrated_postgres_url: str) -> None:
    from sqlalchemy import text

    from ecommerce_agent.agent.models.usage import RunUsage
    from ecommerce_agent.sessions.models import FailureCategory

    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    limits = ResourceLimits(
        tenant_concurrency=1, owner_concurrency=1, reservation_tokens=100, owner_daily_tokens=300
    )
    store = PostgresSessionStore(
        build_session_factory(engine), run_timeout_seconds=30, limits=limits
    )
    try:
        first = await store.begin_run(command(owner))
        usage = RunUsage(
            input_tokens=10, output_tokens=5, model_calls=1, reported_calls=1, complete=True
        )
        await store.finish_run(
            owner,
            FinishRunCommand(
                first.run.run_id,
                RunStatus.FAILED,
                1,
                0,
                FailureCategory.INVALID_MODEL_RESPONSE,
                usage=usage,
            ),
        )
        assert (await store.get_request(owner, first.run.client_request_id)).usage == usage
        second = await store.begin_run(command(owner))
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_runs SET created_at=clock_timestamp()-interval '3 seconds', "
                    "started_at=clock_timestamp()-interval '2 seconds', "
                    "execution_deadline_at=clock_timestamp()-interval '1 second' WHERE id=:id"
                ),
                {"id": second.run.run_id},
            )
        third = await store.begin_run(command(owner))
        assert third.run.status is RunStatus.RUNNING
        assert (
            await store.get_request(owner, second.run.client_request_id)
        ).status is RunStatus.INTERRUPTED
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_concurrent_completion_cancel_has_one_authoritative_outcome(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(reservation_tokens=1),
    )
    try:
        for _ in range(5):
            started = await store.begin_run(command(owner))
            completed, cancellation = await asyncio.gather(
                store.finish_run(
                    owner,
                    FinishRunCommand(
                        started.run.run_id,
                        RunStatus.SUCCEEDED,
                        1,
                        0,
                        user_text="q",
                        assistant_text="a",
                    ),
                ),
                store.cancel_request(owner, started.run.client_request_id),
            )
            final = await store.get_request(owner, started.run.client_request_id)
            assert final.status is completed.status
            if cancellation.cancel_requested:
                assert final.status is RunStatus.INTERRUPTED
                assert (await store.get_session(owner, final.session_id)).history == ()
            else:
                assert cancellation.status is RunStatus.SUCCEEDED
                assert (await store.get_session(owner, final.session_id)).history == (("q", "a"),)
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("pending_call", [False, True])
@pytest.mark.parametrize("expired", [False, True])
async def test_interrupted_cleanup_settles_effective_persisted_usage(
    migrated_postgres_url: str, pending_call: bool, expired: bool
) -> None:
    from sqlalchemy import text

    from ecommerce_agent.agent.models.usage import RunUsage
    from ecommerce_agent.sessions.models import FailureCategory
    from ecommerce_agent.sessions.progress import Progress

    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(reservation_tokens=100),
    )
    try:
        started = await store.begin_run(command(owner))
        usage = RunUsage(
            input_tokens=10, output_tokens=5, model_calls=1, reported_calls=1, complete=True
        )
        if pending_call:
            usage = usage.attempt()
        await store.update_progress(
            owner,
            started.run.client_request_id,
            Progress(
                stage="model" if pending_call else "tool",
                model_step_count=usage.model_calls,
                tool_call_count=1,
                usage=usage,
            ),
        )
        if expired:
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "UPDATE agent_runs SET created_at=clock_timestamp()-interval '3 seconds', "
                        "started_at=clock_timestamp()-interval '2 seconds', "
                        "execution_deadline_at=clock_timestamp()-interval '1 second' WHERE id=:id"
                    ),
                    {"id": started.run.run_id},
                )
            result = await store.get_request(owner, started.run.client_request_id)
        else:
            result = await store.finish_run(
                owner,
                FinishRunCommand(
                    started.run.run_id, RunStatus.INTERRUPTED, 0, 0, FailureCategory.INTERRUPTED
                ),
            )
        assert result.usage == usage
        async with engine.connect() as connection:
            charge = await connection.scalar(
                text("SELECT charged_tokens FROM agent_runs WHERE id=:id"),
                {"id": started.run.run_id},
            )
        assert charge == (100 if pending_call else 15)
    finally:
        await engine.dispose()
