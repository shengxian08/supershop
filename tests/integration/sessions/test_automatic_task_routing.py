"""Automatic direction is saved atomically without changing request replay identity."""

# ruff: noqa: RUF001

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.infrastructure.database.models import AgentRunRow, CustomerRow, TenantRow
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    ExistingRun,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
    StartedRun,
)
from ecommerce_agent.sessions.progress import Progress

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def setup(
    url: str,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession], SessionOwner, PostgresSessionStore]:
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner = SessionOwner(uuid4(), uuid4(), "customer-routing-test")
    async with sessions.begin() as session:
        session.add(TenantRow(id=owner.tenant_id))
        await session.flush()
        session.add(CustomerRow(tenant_id=owner.tenant_id, id=owner.customer_id))
    return engine, sessions, owner, PostgresSessionStore(sessions, run_timeout_seconds=30)


def command(owner: SessionOwner, message: str, session_id: UUID | None = None) -> BeginRunCommand:
    return BeginRunCommand(
        owner,
        uuid4(),
        uuid4(),
        uuid4(),
        session_id,
        "a" * 64,
        durable_message=message,
        auto_task_mode=True,
        routing_message=message,
    )


async def test_auto_mode_persists_execution_but_recovers_original_request_and_replays(
    migrated_postgres_url: str,
) -> None:
    engine, sessions, owner, store = await setup(migrated_postgres_url)
    try:
        cmd = command(owner, "400元以内帮我挑通勤耳机")
        started = await store.begin_run(cmd)
        assert isinstance(started, StartedRun)
        assert started.task_mode == "shopping"
        saved = await store.get_request_input(owner, cmd.client_request_id)
        assert saved.task_mode is None
        async with sessions() as session:
            row = await session.get(AgentRunRow, (owner.tenant_id, started.run.run_id))
            assert row is not None
            assert row.task_mode == "shopping" and row.auto_task_mode
        replay = await store.begin_run(replace(cmd, proposed_run_id=uuid4(), trace_id=uuid4()))
        assert isinstance(replay, ExistingRun) and replay.run.run_id == started.run.run_id
        claimed = await store.claim_next()
        assert claimed is not None
        assert claimed.task_mode == "shopping" and claimed.started.task_mode == "shopping"
        await store.finish_run(
            owner,
            FinishRunCommand(
                started.run.run_id,
                RunStatus.SUCCEEDED,
                1,
                0,
                user_text=cmd.durable_message,
                assistant_text="请补充条件",
                claim_token=claimed.claim_token,
            ),
        )
    finally:
        await engine.dispose()


async def test_followup_reads_completed_task_and_new_aftersale_intent_switches(
    migrated_postgres_url: str,
) -> None:
    engine, _, owner, store = await setup(migrated_postgres_url)
    try:
        first = await store.begin_run(command(owner, "挑一款耳机"))
        claimed = await store.claim_next()
        assert claimed is not None
        await store.finish_run(
            owner,
            FinishRunCommand(
                first.run.run_id,
                RunStatus.SUCCEEDED,
                1,
                0,
                user_text="挑一款耳机",
                assistant_text="请补充预算",
                presentation=Presentation(
                    blocks=(
                        TaskOutcomeBlock(
                            data=TaskOutcome(
                                task_mode="shopping",
                                outcome="needs_input",
                                constraints={"product_type": "headphones"},
                            )
                        ),
                    )
                ),
                claim_token=claimed.claim_token,
            ),
        )
        follow = await store.begin_run(
            command(owner, "预算改成250元，其他要求不变", first.run.session_id)
        )
        assert isinstance(follow, StartedRun)
        assert follow.task_mode == "shopping"
        next_claim = await store.claim_next()
        assert next_claim is not None
        await store.finish_run(
            owner,
            FinishRunCommand(
                follow.run.run_id,
                RunStatus.SUCCEEDED,
                1,
                0,
                user_text="预算改成250元",
                assistant_text="请选择商品",
                claim_token=next_claim.claim_token,
            ),
        )
        aftersale = await store.begin_run(command(owner, "现在帮我退货", first.run.session_id))
        assert isinstance(aftersale, StartedRun)
        assert aftersale.task_mode == "aftersales"
        last_claim = await store.claim_next()
        assert last_claim is not None
        await store.finish_run(
            owner,
            FinishRunCommand(
                aftersale.run.run_id,
                RunStatus.SUCCEEDED,
                1,
                0,
                user_text="现在帮我退货",
                assistant_text="请选择订单",
                claim_token=last_claim.claim_token,
            ),
        )
    finally:
        await engine.dispose()


async def test_recent_order_tool_progress_is_a_database_approved_name(
    migrated_postgres_url: str,
) -> None:
    engine, _, owner, store = await setup(migrated_postgres_url)
    try:
        started = await store.begin_run(command(owner, "帮我退款"))
        claimed = await store.claim_next()
        assert claimed is not None
        updated = await store.update_claim_progress(
            owner,
            started.run.client_request_id,
            Progress(
                stage="tool",
                model_step_count=1,
                tool_call_count=1,
                tool_name="list_customer_orders",
                usage=RunUsage(),
            ),
            claimed.claim_token,
        )
        assert updated.tool_name == "list_customer_orders"
    finally:
        await engine.dispose()
