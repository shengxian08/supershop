import hashlib
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.application.contracts import RequestContext
from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.models.interaction import UiContext, UiEntity, WorkflowStep
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import (
    FailureCategory,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
    StartedRun,
)
from tests.agent.application.test_interaction_transport import (
    ContextRunner,
    legacy_context_near_budget,
    workflow_plan,
)
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_legacy_context_retry_keeps_digest_until_candidate_prefix_is_true(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    runner = ContextRunner()
    service = PersistentAgentChatService(runner, store)
    page = UiContext(page="shop", candidates=(UiEntity(kind="product", id=uuid4()),))
    message = "看看第一件详情"
    legacy_fields = {
        "message": message, "session_id": None,
        "ui_context": page.model_dump(mode="json", exclude={"candidates_prefix"}),
    }
    legacy_digest = hashlib.sha256(json.dumps(
        legacy_fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()
    request = replace(
        command(owner), durable_message=message, request_fingerprint=legacy_digest, ui_context=page,
    )
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    try:
        original = (await store.begin_run(request)).run
        repeated = await service.submit(
            context=RequestContext(uuid4(), uuid4(), actor), message=message,
            client_request_id=request.client_request_id,
            ui_context=page.model_copy(update={"candidates_prefix": False}),
        )
        assert repeated.run_id == original.run_id
        assert not runner.contexts
        with pytest.raises(SessionStoreError) as changed:
            await service.submit(
                context=RequestContext(uuid4(), uuid4(), actor), message=message,
                client_request_id=request.client_request_id,
                ui_context=page.model_copy(update={"candidates_prefix": True}),
            )
        assert changed.value.code is SessionStoreErrorCode.REQUEST_CONFLICT
        saved = await store.get_request_input(owner, request.client_request_id)
        assert saved.ui_context is not None and not saved.ui_context.candidates_prefix
    finally:
        await store.cancel_request(owner, request.client_request_id)
        await engine.dispose()


async def test_near_budget_legacy_context_persists_restores_and_replays_default_false(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    original = legacy_context_near_budget()
    page = UiContext.model_validate(original)
    fields = {"message": "核对页面候选", "session_id": None, "ui_context": original}
    digest = hashlib.sha256(json.dumps(
        fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()
    request = replace(
        command(owner), durable_message="核对页面候选", request_fingerprint=digest, ui_context=page,
    )
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    service = PersistentAgentChatService(ContextRunner(), store)
    try:
        run = (await store.begin_run(request)).run
        async with engine.connect() as connection:
            assert await connection.scalar(text(
                "SELECT octet_length(ui_context::text) FROM agent_runs WHERE id=:id"
            ), {"id": run.run_id}) == 8180
        restored = await store.get_request_input(owner, request.client_request_id)
        assert restored.ui_context is not None
        assert restored.ui_context.model_dump(mode="json") == original
        replay = await service.submit(
            context=RequestContext(uuid4(), uuid4(), actor), message="核对页面候选",
            client_request_id=request.client_request_id,
            ui_context=UiContext.model_validate({**original, "candidates_prefix": False}),
        )
        assert replay.run_id == run.run_id
        with pytest.raises(ValidationError):
            UiContext.model_validate({**original, "candidates_prefix": True})
    finally:
        await store.cancel_request(owner, request.client_request_id)
        await engine.dispose()


async def test_page_context_survives_queue_claim_recovery_and_conflict(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    page = UiContext(page="shop", selection=(UiEntity(kind="product", id=uuid4()),))
    try:
        submitted = replace(command(owner), durable_message="比较选中商品", ui_context=page)
        run = (await store.begin_run(submitted)).run
        assert (await store.get_request_input(owner, run.client_request_id)).ui_context == page
        claim = await store.claim_next()
        assert claim is not None and claim.ui_context == page
        assert claim.started.ui_context == page
        saved_plan = workflow_plan(run.run_id)
        terminal = await store.finish_run(
            owner,
            replace(
                success(run.run_id),
                claim_token=claim.claim_token,
                workflow=saved_plan,
            ),
        )
        assert terminal.workflow == saved_plan
        assert (await store.get_request(owner, run.client_request_id)).workflow == saved_plan
        assert (await store.list_runs(owner, run.session_id)).runs[0].workflow == saved_plan
        replayed = await store.get_request_result(owner, run.client_request_id)
        assert replayed.run.workflow == saved_plan
        with pytest.raises(SessionStoreError) as conflict:
            await store.begin_run(replace(submitted, request_fingerprint="b" * 64))
        assert conflict.value.code is SessionStoreErrorCode.REQUEST_CONFLICT
        assert (await store.get_request_input(owner, run.client_request_id)).ui_context == page
    finally:
        await engine.dispose()


async def test_explicit_continuation_requires_full_original_owner(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        root = (await store.begin_run(replace(command(owner), durable_message="比较已选商品"))).run
        root_claim = await store.claim_next()
        assert root_claim is not None and root_claim.started.run.run_id == root.run_id
        plan = workflow_plan(root.run_id)
        await store.finish_run(
            owner, replace(success(root.run_id), workflow=plan, claim_token=root_claim.claim_token)
        )
        page = UiContext(page="agent", workflow_id=root.run_id)
        other = SessionOwner(owner.tenant_id, owner.customer_id, "other-subject")
        with pytest.raises(SessionStoreError) as forbidden:
            await store.begin_run(replace(command(other), ui_context=page))
        assert forbidden.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        continued = await store.begin_run(
            replace(
                command(owner),
                durable_message="继续",
                ui_context=page,
            )
        )
        assert isinstance(continued, StartedRun)
        assert continued.workflow == plan
        claim = await store.claim_next()
        assert claim is not None and claim.started.workflow == plan
        failed = await store.finish_run(
            owner,
            FinishRunCommand(
                continued.run.run_id,
                RunStatus.FAILED,
                1,
                0,
                FailureCategory.MODEL_PROVIDER_FAILED,
                claim_token=claim.claim_token,
                workflow=plan.model_copy(update={"status": "failed"}),
            ),
        )
        assert failed.workflow is not None and failed.workflow.id == root.run_id
        assert failed.workflow.status == "failed"
    finally:
        await engine.dispose()


async def test_json_database_budgets_reject_oversized_context_and_workflow(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        run = (await store.begin_run(command(owner))).run
        for column, size in (("ui_context", 8192), ("workflow_plan", 32768)):
            async with engine.connect() as connection, connection.begin():
                with pytest.raises(IntegrityError):
                    await connection.execute(
                        text(f"UPDATE agent_runs SET {column}=CAST(:value AS jsonb) WHERE id=:id"),
                        {"id": run.run_id, "value": json.dumps({"padding": "界" * size})},
                    )
    finally:
        await engine.dispose()


async def test_demotion_hides_manager_workflows_and_stops_a_queued_continuation(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    values = {"tenant": owner.tenant_id, "customer": owner.customer_id, "subject": owner.subject}
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO catalog_memberships "
                    "(tenant_id,customer_id,actor_subject,role,is_active) "
                    "VALUES (:tenant,:customer,:subject,'catalog_manager',true)"
                ),
                values,
            )
        root_command = replace(command(owner), durable_message="核实当前商家原退款")
        root = (await store.begin_run(root_command)).run
        root_claim = await store.claim_next()
        assert root_claim is not None and root_claim.started.run.run_id == root.run_id
        plan = workflow_plan(root.run_id).model_copy(
            update={
                "steps": (
                    WorkflowStep(
                        id="refund",
                        kind="refund_lookup",
                        title="核实退款",
                        status="needs_input",
                        operation="managed_refund",
                    ),
                )
            }
        )
        await store.finish_run(
            owner, replace(success(root.run_id), workflow=plan, claim_token=root_claim.claim_token)
        )
        page = UiContext(page="agent", workflow_id=root.run_id)
        continued = await store.begin_run(
            replace(
                command(owner),
                durable_message="继续",
                ui_context=page,
            )
        )
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE catalog_memberships SET role='catalog_editor' "
                    "WHERE tenant_id=:tenant AND customer_id=:customer AND actor_subject=:subject"
                ),
                values,
            )
        assert (await store.get_request(owner, root.client_request_id)).workflow is None
        assert (await store.list_runs(owner, root.session_id)).runs[0].workflow is None
        replay = await store.begin_run(root_command)
        assert replay.run.workflow is None
        assert "private answer" not in str(replay)
        assert "private answer" not in str((await store.list_turns(owner, root.session_id)).turns)
        session = await store.get_session(owner, root.session_id)
        assert "private answer" not in str(session.history)
        assert await store.claim_next() is None
        blocked = await store.get_request(owner, continued.run.client_request_id)
        assert blocked.status is RunStatus.FAILED
        assert blocked.failure_category is FailureCategory.TASK_ACCESS_DENIED
        assert blocked.workflow is None
        with pytest.raises(SessionStoreError):
            await store.begin_run(replace(command(owner), ui_context=page))
    finally:
        await engine.dispose()
