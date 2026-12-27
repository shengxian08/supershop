# ruff: noqa: RUF001 -- synthetic Chinese user goals retain natural punctuation.
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.models.interaction import UiContext, UiEntity, WorkflowPlan, WorkflowStep
from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import SessionOwner, StartedRun
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
GOAL = "比较300元以内的耳机并准备2件购物车，不付款。"


async def isolated_owner(database_url: str) -> SessionOwner:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("TRUNCATE tenants CASCADE"))
    finally:
        await engine.dispose()
    return await seed_owner(database_url)


async def test_repeated_continuations_keep_last_terminal_progress_and_owned_goal(
    migrated_postgres_url: str,
) -> None:
    owner = await isolated_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    try:
        root = (await store.begin_run(replace(command(owner), durable_message=GOAL))).run
        first_claim = await store.claim_next()
        assert first_claim is not None
        plan = WorkflowPlan(
            id=root.run_id,
            title="比较后准备购物车",
            task_mode="shopping",
            steps=(
                WorkflowStep(id="search", kind="search", title="搜索", status="completed"),
                WorkflowStep(id="compare", kind="compare", title="比较", status="needs_input"),
                WorkflowStep(id="quote", kind="quote", title="报价", status="pending"),
            ),
        )
        await store.finish_run(
            owner, replace(success(root.run_id), claim_token=first_claim.claim_token, workflow=plan)
        )
        first = await store.begin_run(
            replace(
                command(owner),
                durable_message="继续比较",
                ui_context=UiContext(page="agent", workflow_id=root.run_id),
            )
        )
        assert isinstance(first, StartedRun)
        claim = await store.claim_next()
        assert claim is not None
        advanced = plan.model_copy(
            update={
                "steps": (
                    plan.steps[0],
                    plan.steps[1].model_copy(update={"status": "completed"}),
                    plan.steps[2],
                )
            }
        )
        await store.finish_run(
            owner,
            replace(success(first.run.run_id), claim_token=claim.claim_token, workflow=advanced),
        )
        second = await store.begin_run(
            replace(
                command(owner),
                durable_message="继续报价",
                ui_context=UiContext(page="agent", workflow_id=root.run_id),
            )
        )
        assert isinstance(second, StartedRun)
        assert second.workflow is not None and second.workflow.steps[1].status == "completed"
        assert second.workflow_goal == GOAL
        assert GOAL not in repr(second)
        projected = await PostgresWorkflowRepository(factory).get(actor, root.run_id)
        assert projected.steps[1].status == "completed"
        next_claim = await store.claim_next()
        assert next_claim is not None and next_claim.started.workflow_goal == GOAL
        assert next_claim.started.workflow is not None
        assert next_claim.started.workflow.steps[1].status == "completed"
        await store.finish_run(
            owner,
            replace(
                success(second.run.run_id), claim_token=next_claim.claim_token, workflow=advanced
            ),
        )
    finally:
        await engine.dispose()


async def test_natural_reason_reply_inherits_root_without_changing_request_snapshot(
    migrated_postgres_url: str,
) -> None:
    owner = await isolated_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    try:
        root = (
            await store.begin_run(
                replace(
                    command(owner),
                    durable_message="为原订单准备售后申请，请等我补充原因。",
                    task_mode="aftersales",
                )
            )
        ).run
        claim = await store.claim_next()
        assert claim is not None
        plan = WorkflowPlan(
            id=root.run_id,
            title="准备售后申请",
            task_mode="aftersales",
            steps=(
                WorkflowStep(
                    id="reason",
                    kind="aftersale_request",
                    title="准备申请",
                    status="needs_input",
                    target=UiEntity(kind="order", id=uuid4()),
                    missing_fields=("reason",),
                ),
            ),
        )
        await store.finish_run(
            owner, replace(success(root.run_id), claim_token=claim.claim_token, workflow=plan)
        )
        snapshot = UiContext(page="agent")
        reply = replace(
            command(owner),
            session_id=root.session_id,
            durable_message="包装破损",
            auto_task_mode=True,
            ui_context=snapshot,
            request_fingerprint="b" * 64,
        )
        admitted = await store.begin_run(reply)
        assert isinstance(admitted, StartedRun)
        assert admitted.workflow is not None and admitted.workflow.id == root.run_id
        assert admitted.task_mode == "aftersales"
        saved = await store.get_request_input(owner, admitted.run.client_request_id)
        assert saved.ui_context == snapshot and saved.ui_context.workflow_id is None
        claim = await store.claim_next()
        assert claim is not None and claim.started.workflow is not None
        assert claim.started.workflow.id == root.run_id and claim.ui_context == snapshot
        await store.finish_run(
            owner,
            replace(success(admitted.run.run_id), claim_token=claim.claim_token, workflow=plan),
        )
        actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
        page = await PostgresWorkflowRepository(factory).list(actor)
        assert [item.id for item in page.items] == [root.run_id]
        new_topic = await store.begin_run(
            replace(
                command(owner),
                session_id=root.session_id,
                durable_message="推荐一盏台灯",
                auto_task_mode=True,
            )
        )
        assert isinstance(new_topic, StartedRun) and new_topic.workflow is None
        assert new_topic.workflow_goal is None
        new_claim = await store.claim_next()
        assert new_claim is not None and new_claim.started.run.run_id == new_topic.run.run_id
        await store.finish_run(
            owner, replace(success(new_topic.run.run_id), claim_token=new_claim.claim_token)
        )
    finally:
        await engine.dispose()


async def test_cross_session_goal_requires_original_owner_and_available_original_text(
    migrated_postgres_url: str,
) -> None:
    owner = await isolated_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        root = (await store.begin_run(command(owner))).run
        plan = WorkflowPlan(
            id=root.run_id,
            title="旧任务",
            steps=(WorkflowStep(id="compare", kind="compare", title="比较", status="needs_input"),),
        )
        await store.finish_run(owner, replace(success(root.run_id), workflow=plan))
        page = UiContext(page="agent", workflow_id=root.run_id)
        with pytest.raises(SessionStoreError) as missing:
            await store.begin_run(replace(command(owner), ui_context=page))
        assert missing.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
        other = SessionOwner(owner.tenant_id, owner.customer_id, "another-subject")
        with pytest.raises(SessionStoreError) as forbidden:
            await store.begin_run(replace(command(other), ui_context=page))
        assert forbidden.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
    finally:
        await engine.dispose()
