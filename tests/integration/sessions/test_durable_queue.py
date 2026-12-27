import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.application.contracts import RequestContext
from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.models.contracts import ConversationMessage
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import (
    ExistingRun,
    FinishRunCommand,
    RunStatus,
    RunView,
    SessionOwner,
)
from ecommerce_agent.sessions.progress import Progress
from ecommerce_agent.tools.contracts import ToolContext
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success


class DurableRunner:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.response_modes: list[str | None] = []
        self.entered = asyncio.Event()
        self.release: asyncio.Event | None = None

    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        history: tuple[ConversationMessage, ...] = (),
        references: SessionReferences = EMPTY_REFERENCES,
        response_mode: str | None = None,
        task_mode: TaskMode | None = None,
    ) -> AgentRunSuccess:
        self.calls.append(user_message)
        self.response_modes.append(response_mode)
        self.entered.set()
        if self.release is not None:
            await self.release.wait()
        return AgentRunSuccess(run_id=run_id, answer="done", model_steps=1, tool_calls=0)


pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_durable_admission_survives_restart_and_fences_completion(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        assert hasattr(store, "claim_next"), "Durable queue must claim before execution"
        submitted = replace(
            command(owner),
            durable_message="private prompt",
            response_mode="detailed",
        )
        run = (await store.begin_run(submitted)).run
        assert isinstance(await store.begin_run(submitted), ExistingRun)
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_runs SET started_at=started_at-interval '2 minutes', "
                    "created_at=created_at-interval '2 minutes' "
                    "WHERE id=:id"
                ),
                {"id": run.run_id},
            )
        assert await store.interrupt_expired_runs(limit=10) == 0
        restarted = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
        claims = await asyncio.gather(store.claim_next(), restarted.claim_next())
        claimed = [claim for claim in claims if claim is not None]
        assert len(claimed) == 1
        claim = claimed[0]
        assert claim.message == "private prompt"
        assert claim.response_mode == "detailed"
        stale = await store.finish_run(owner, replace(success(run.run_id), claim_token=uuid4()))
        assert stale.status is RunStatus.RUNNING
        finished = await store.finish_run(
            owner, replace(success(run.run_id), claim_token=claim.claim_token)
        )
        assert finished.status is RunStatus.SUCCEEDED
        assert (
            await store.get_request_input(owner, run.client_request_id)
        ).message == "private prompt"
        original = await store.get_request_input(owner, run.client_request_id)
        assert original.response_mode == "detailed"
        assert await store.claim_next() is None
    finally:
        await engine.dispose()


async def test_worker_executes_admission_independently_and_reads_result(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    runner = DurableRunner()
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    service = PersistentAgentChatService(runner, store, telemetry=telemetry)
    try:
        assert hasattr(service, "submit"), "Submission must not execute the provider"
        actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
        request_id = uuid4()
        run = await service.submit(
            context=RequestContext(uuid4(), uuid4(), actor),
            message="question",
            client_request_id=request_id,
            response_mode="concise",
        )
        assert run.status is RunStatus.RUNNING
        assert runner.calls == []
        assert await service.work_once()
        result = await service.get_result(actor, request_id, uuid4())
        assert result.answer == "done"
        assert len(runner.calls) == 1
        assert runner.response_modes == ["concise"]
        assert not await service.work_once()
        output = telemetry.render_metrics().decode()
        assert 'durable_worker_events_total{event="claimed"} 1.0' in output
        assert 'durable_worker_events_total{event="completed"} 1.0' in output
        assert 'durable_worker_events_total{event="idle"} 1.0' in output
        run_spans = [span for span in exporter.get_finished_spans() if span.name == "agent.run"]
        assert len(run_spans) == 1
        assert run_spans[0].attributes is not None
        assert run_spans[0].attributes["request_trace_id"] == str(run.trace_id)
    finally:
        await telemetry.aclose()
        await engine.dispose()


async def test_queued_cancel_releases_reservation_without_claim_and_retains_input(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        submitted = replace(command(owner), durable_message="cancel before provider")
        run = (await store.begin_run(submitted)).run
        cancelled = await store.cancel_request(owner, run.client_request_id)
        assert cancelled.status is RunStatus.INTERRUPTED
        assert await store.claim_next() is None
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT charged_tokens FROM agent_runs WHERE id=:id"), {"id": run.run_id}
                )
                == 0
            )
        assert (
            await store.get_request_input(owner, run.client_request_id)
        ).message == submitted.durable_message
        replay = await store.begin_run(submitted)
        assert replay.run.status is RunStatus.INTERRUPTED
        with pytest.raises(SessionStoreError) as conflict:
            await store.begin_run(replace(submitted, request_fingerprint="b" * 64))
        assert conflict.value.code is SessionStoreErrorCode.REQUEST_CONFLICT
    finally:
        await engine.dispose()


async def test_expired_claim_never_reexecutes_and_stale_progress_cannot_mutate(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        run = (await store.begin_run(replace(command(owner), durable_message="lost work"))).run
        claim = await store.claim_next()
        assert claim is not None
        progress = Progress(
            stage="model", model_step_count=1, tool_call_count=0, usage=RunUsage(model_calls=1)
        )
        stale = await store.update_claim_progress(owner, run.client_request_id, progress, uuid4())
        assert stale.model_step_count == 0
        valid = await store.update_claim_progress(
            owner, run.client_request_id, progress, claim.claim_token
        )
        assert valid.model_step_count == 1
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_runs SET "
                    "execution_deadline_at=started_at+interval '1 microsecond' "
                    "WHERE id=:id"
                ),
                {"id": run.run_id},
            )
        assert await store.interrupt_expired_runs(limit=1) == 1
        assert await store.claim_next() is None
        before = await store.get_request(owner, run.client_request_id)
        after = await store.update_claim_progress(
            owner, run.client_request_id, progress, claim.claim_token
        )
        assert before == after
        assert after.status is RunStatus.INTERRUPTED
        async with engine.connect() as connection:
            reserved, charged = (
                await connection.execute(
                    text("SELECT reserved_tokens, charged_tokens FROM agent_runs WHERE id=:id"),
                    {"id": run.run_id},
                )
            ).one()
            assert charged == reserved > 0
    finally:
        await engine.dispose()


async def test_cancel_claimed_and_worker_shutdown_stop_owned_execution(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    telemetry = OtelTelemetry()
    try:
        for cancel in (True, False):
            runner = DurableRunner()
            runner.release = asyncio.Event()
            service = PersistentAgentChatService(runner, store, telemetry=telemetry)
            request_id = uuid4()
            await service.submit(
                context=RequestContext(uuid4(), uuid4(), actor),
                message="wait",
                client_request_id=request_id,
            )
            async with asyncio.timeout(5):
                async with service.workers():
                    await runner.entered.wait()
                    if cancel:
                        await service.cancel_request(actor, request_id)
                        while (
                            await service.get_request(actor, request_id)
                        ).status is RunStatus.RUNNING:
                            await asyncio.sleep(0.02)
            assert (await service.get_request(actor, request_id)).status is RunStatus.INTERRUPTED
            assert len(runner.calls) == 1
            assert await store.claim_next() is None
            metrics = telemetry.render_metrics().decode()
            assert "durable_workers_active 0.0" in metrics
            assert 'durable_worker_events_total{event="execution_failed"} 0.0' in metrics
    finally:
        await telemetry.aclose()
        await engine.dispose()


async def test_worker_completion_storage_failure_is_counted_and_interrupted(
    migrated_postgres_url: str,
) -> None:
    class FailingCompletionStore(PostgresSessionStore):
        async def finish_run(self, owner: SessionOwner, command: FinishRunCommand) -> RunView:
            if command.status is RunStatus.SUCCEEDED:
                raise RuntimeError("PRIVATE_STORAGE_FAILURE_AND_QUESTION")
            return await super().finish_run(owner, command)

    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    store = FailingCompletionStore(build_session_factory(engine), run_timeout_seconds=30)
    runner = DurableRunner()
    service = PersistentAgentChatService(runner, store, telemetry=telemetry)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    request_id = uuid4()
    try:
        run = await service.submit(
            context=RequestContext(uuid4(), uuid4(), actor),
            message="PRIVATE_STORAGE_FAILURE_AND_QUESTION",
            client_request_id=request_id,
        )
        with pytest.raises(RuntimeError, match="PRIVATE_STORAGE_FAILURE"):
            await service.work_once()
        assert (await service.get_request(actor, request_id)).status is RunStatus.INTERRUPTED
        assert not (await service.list_turns(actor, run.session_id)).turns
        metrics = telemetry.render_metrics().decode()
        assert 'durable_worker_events_total{event="execution_failed"} 1.0' in metrics
        assert 'durable_worker_events_total{event="completed"} 0.0' in metrics
        assert "PRIVATE" not in metrics
        for span in exporter.get_finished_spans():
            assert not span.events
            assert "PRIVATE" not in str(span.attributes)
            assert span.status.description is None
    finally:
        await telemetry.aclose()
        await engine.dispose()


async def test_durable_payload_cascades_with_session_retention(migrated_postgres_url: str) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        run = (await store.begin_run(replace(command(owner), durable_message="retained"))).run
        await store.cancel_request(owner, run.client_request_id)
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE agent_sessions SET "
                    "last_activity_at=statement_timestamp()-interval '40 days', "
                    "created_at=statement_timestamp()-interval '41 days', "
                    "updated_at=statement_timestamp()-interval '40 days' WHERE id=:id"
                ),
                {"id": run.session_id},
            )
        assert await store.prune_expired_sessions(limit=1) == 1
        with pytest.raises(SessionStoreError) as absent:
            await store.get_request_input(owner, run.client_request_id)
        assert absent.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
    finally:
        await engine.dispose()


async def test_atomic_concurrent_admission_and_quota_rejection_leave_no_orphan(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(
        build_session_factory(engine),
        run_timeout_seconds=30,
        limits=ResourceLimits(owner_concurrency=1),
    )
    try:
        submitted = replace(command(owner), durable_message="one durable admission")
        first, replay = await asyncio.gather(store.begin_run(submitted), store.begin_run(submitted))
        assert first.run.run_id == replay.run.run_id
        with pytest.raises(SessionStoreError) as quota:
            await store.begin_run(replace(command(owner), durable_message="rejected"))
        assert quota.value.code is SessionStoreErrorCode.RESOURCE_LIMIT_REACHED
        async with engine.connect() as connection:
            for table in ("agent_runs", "agent_sessions"):
                assert (
                    await connection.scalar(
                        text(f"SELECT count(*) FROM {table} WHERE tenant_id=:tenant"),
                        {"tenant": owner.tenant_id},
                    )
                    == 1
                )
        await store.cancel_request(owner, first.run.client_request_id)
    finally:
        await engine.dispose()


async def test_sync_request_cannot_be_reinterpreted_as_durable_input(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        submitted = command(owner)
        run = (await store.begin_run(submitted)).run
        with pytest.raises(SessionStoreError) as conflict:
            await store.begin_run(replace(submitted, durable_message="not the original input"))
        assert conflict.value.code is SessionStoreErrorCode.REQUEST_CONFLICT
        with pytest.raises(SessionStoreError) as absent:
            await store.get_request_input(owner, run.client_request_id)
        assert absent.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
    finally:
        await engine.dispose()


async def test_unclaimed_admission_has_24_hour_deadline_and_expires_without_spending(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        run = (await store.begin_run(replace(command(owner), durable_message="old queue"))).run
        async with engine.begin() as connection:
            seconds = await connection.scalar(
                text(
                    "SELECT EXTRACT(EPOCH FROM execution_deadline_at-started_at) "
                    "FROM agent_runs WHERE id=:id"
                ),
                {"id": run.run_id},
            )
            assert seconds == 86400
            await connection.execute(
                text(
                    "UPDATE agent_runs SET "
                    "execution_deadline_at=started_at+interval '1 microsecond' "
                    "WHERE id=:id"
                ),
                {"id": run.run_id},
            )
        assert await store.claim_next() is None
        assert (
            await store.get_request(owner, run.client_request_id)
        ).status is RunStatus.INTERRUPTED
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT charged_tokens FROM agent_runs WHERE id=:id"), {"id": run.run_id}
                )
                == 0
            )
    finally:
        await engine.dispose()
