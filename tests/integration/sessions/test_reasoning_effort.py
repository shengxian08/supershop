from dataclasses import replace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.application.contracts import RequestContext
from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.agent.models.preferences import ReasoningEffort
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.models import RunStatus
from tests.agent.application.test_interaction_transport import workflow_plan
from tests.agent.application.test_reasoning_effort_transport import EFFORTS, EffortRunner
from tests.api.test_app import AlwaysReadyProbe
from tests.integration.sessions.test_durable_queue import DurableRunner
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("effort", EFFORTS)
async def test_four_gears_survive_admission_refresh_claim_retry_and_completion(
    migrated_postgres_url: str, effort: ReasoningEffort,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    runner, request_id = EffortRunner(), uuid4()
    app = create_http_app(app_name="durable-effort-contract")
    install_api_dependencies(app, ApiDependencies(
        AgentChatService(runner), StaticActorResolver(actor), AlwaysReadyProbe(),
        persistent_chat_service=PersistentAgentChatService(runner, store),
    ))
    body = {
        "message": "check selected product", "client_request_id": str(request_id),
        "reasoning_effort": effort, "response_mode": "concise",
        "ui_context": {"page": "shop"},
    }
    reserved = False
    try:
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            admitted = await client.post("/agent/requests", json=body)
            assert admitted.status_code == 202
            reserved = True
            run_id = admitted.json()["run_id"]
            original = await client.get(f"/agent/requests/{request_id}/input")
            assert original.status_code == 200
            assert original.json()["reasoning_effort"] == effort
            assert original.json()["response_mode"] == "concise"
            replay = await client.post("/agent/requests", json=body)
            assert replay.status_code == 202 and replay.json()["run_id"] == run_id
            changed = await client.post("/agent/requests", json={
                **body, "reasoning_effort": EFFORTS[(EFFORTS.index(effort) + 1) % 4],
            })
            assert changed.status_code == 409
            assert changed.json()["error"]["code"] == "REQUEST_CONFLICT"
            # A fresh store represents a worker recovering the persisted request.
            recovered_store = PostgresSessionStore(factory, run_timeout_seconds=30)
            claim = await recovered_store.claim_next()
            assert claim is not None and str(claim.started.run.run_id) == run_id
            assert claim.reasoning_effort == claim.started.reasoning_effort == effort
            saved_input = await recovered_store.get_request_input(owner, request_id)
            assert saved_input.reasoning_effort == effort
            await recovered_store.finish_run(
                owner, replace(success(claim.started.run.run_id), claim_token=claim.claim_token),
            )
            completed_replay = await client.post("/agent/requests", json=body)
            assert completed_replay.status_code == 200
            assert completed_replay.json()["run_id"] == run_id
            restored = await client.get(f"/agent/requests/{request_id}/input")
            assert restored.json()["reasoning_effort"] == effort
            result = await client.get(f"/agent/requests/{request_id}/result")
            assert result.status_code == 200
            assert not runner.efforts
    finally:
        if reserved:
            await store.cancel_request(owner, request_id)
        await engine.dispose()


@pytest.mark.parametrize("effort", EFFORTS)
async def test_restarted_worker_dispatches_the_stored_effort_to_runner(
    migrated_postgres_url: str, effort: ReasoningEffort,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    request_id, runner = uuid4(), EffortRunner()
    reserved = False
    try:
        await PersistentAgentChatService(runner, store).submit(
            context=RequestContext(uuid4(), uuid4(), actor), message="check order",
            client_request_id=request_id, reasoning_effort=effort,
        )
        reserved = True
        recovered = PersistentAgentChatService(
            runner, PostgresSessionStore(factory, run_timeout_seconds=30),
        )
        assert await recovered.work_once()
        assert runner.efforts == [effort]
        assert (await recovered.get_request(actor, request_id)).status is RunStatus.SUCCEEDED
        assert (await recovered.get_input(actor, request_id)).reasoning_effort == effort
    finally:
        if reserved:
            await store.cancel_request(owner, request_id)
        await engine.dispose()


@pytest.mark.parametrize("effort", EFFORTS)
async def test_synchronous_run_persists_the_explicit_effort(
    migrated_postgres_url: str, effort: ReasoningEffort,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    runner = EffortRunner()
    try:
        result = await PersistentAgentChatService(runner, store).chat(
            context=RequestContext(uuid4(), uuid4(), actor), message="check order",
            reasoning_effort=effort,
        )
        assert result.run.status is RunStatus.SUCCEEDED and runner.efforts == [effort]
        async with engine.connect() as connection:
            saved = await connection.scalar(text(
                "SELECT reasoning_effort FROM agent_runs WHERE id=:id"
            ), {"id": result.run.run_id})
        assert saved == effort
    finally:
        await engine.dispose()


async def test_old_durable_request_keeps_null_and_legacy_runner_keywords(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    runner, request_id = DurableRunner(), uuid4()
    service = PersistentAgentChatService(runner, store)
    try:
        await service.submit(
            context=RequestContext(uuid4(), uuid4(), actor), message="legacy question",
            client_request_id=request_id,
        )
        assert (await service.get_input(actor, request_id)).reasoning_effort is None
        assert await service.work_once()
        assert runner.calls == ["legacy question"]
        assert (await service.get_request(actor, request_id)).status is RunStatus.SUCCEEDED
    finally:
        await store.cancel_request(owner, request_id)
        await engine.dispose()


@pytest.mark.parametrize("effort", [None, "xhigh"])
async def test_a_new_workflow_continuation_keeps_its_own_request_effort(
    migrated_postgres_url: str, effort: ReasoningEffort | None,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    runner, request_id = EffortRunner(), uuid4()
    service = PersistentAgentChatService(runner, store)
    reserved = False
    try:
        original = await store.begin_run(replace(
            command(owner), durable_message="compare selected products", reasoning_effort="low",
        ))
        original_claim = await store.claim_next()
        assert original_claim is not None
        assert original_claim.started.run.run_id == original.run.run_id
        await store.finish_run(owner, replace(
            success(original.run.run_id), claim_token=original_claim.claim_token,
            workflow=workflow_plan(original.run.run_id),
        ))
        await service.submit(
            context=RequestContext(uuid4(), uuid4(), actor), message="continue",
            client_request_id=request_id, reasoning_effort=effort,
            ui_context=UiContext(page="agent", workflow_id=original.run.run_id),
        )
        reserved = True
        assert (await service.get_input(actor, request_id)).reasoning_effort == effort
        original_input = await service.get_input(actor, original.run.client_request_id)
        assert original_input.reasoning_effort == "low"
        assert await service.work_once()
        assert runner.efforts == [effort]
    finally:
        if reserved:
            await store.cancel_request(owner, request_id)
        await engine.dispose()


async def test_database_rejects_an_unsupported_effort_without_changing_the_run(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        run = (await store.begin_run(command(owner))).run
        async with engine.begin() as connection:
            with pytest.raises(IntegrityError):
                await connection.execute(text(
                    "UPDATE agent_runs SET reasoning_effort='max' WHERE id=:id"
                ), {"id": run.run_id})
        await store.finish_run(owner, success(run.run_id))
    finally:
        await engine.dispose()
