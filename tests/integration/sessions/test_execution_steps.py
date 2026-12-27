from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.execution.models import DisplayField, StepDisplay, StepEvent
from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    AgentSessionRow,
    CatalogMembershipRow,
)
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.errors import SessionStoreError
from ecommerce_agent.sessions.models import (
    FailureCategory,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
    StartedRun,
)
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory
from tests.integration.sessions.test_session_store import command

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def owner() -> SessionOwner:
    return SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "")


async def started(factory: async_sessionmaker[AsyncSession]) -> UUID:
    result = await PostgresSessionStore(factory, run_timeout_seconds=300).begin_run(
        command(owner())
    )
    assert isinstance(result, StartedRun)
    return result.run.run_id


def event(step: int = 1, tool: bool = False, done: bool = False) -> StepEvent:
    return StepEvent(
        sequence=step * 2 - (not tool),
        model_step=step,
        kind="tool" if tool else "model",
        tool_name="propose_image_task" if tool else None,
        status="succeeded" if done else "running",
        duration_ms=5 if done else None,
        display=StepDisplay(
            input=(
                DisplayField(
                    key="prompt" if tool else "user_message",
                    value="PRIVATE_IMAGE" if tool else "my question",
                ),
            )
        ),
    )


async def test_start_finish_identity_role_and_interruption(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    run, repo = await started(factory), PostgresStepStore(factory)
    await repo.record(owner(), run, event())
    await repo.record(owner(), run, event())
    await repo.record(owner(), run, event(done=True))
    await repo.record(owner(), run, event(done=True))
    await repo.record(owner(), run, event(tool=True))
    page = await repo.read(owner(), run)
    assert [s.status for s in page.items] == ["succeeded", "running"]
    assert page.items[1].display.input[0].value == "PRIVATE_IMAGE"
    assert page.access_role == "catalog_manager"
    with pytest.raises(SessionStoreError):
        await repo.read(SessionOwner(owner().tenant_id, owner().customer_id, "other"), run)
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).values(is_active=False))
    restricted = await repo.read(owner(), run)
    assert restricted.access_role is None and len(restricted.items) == 1
    assert "PRIVATE_IMAGE" not in restricted.model_dump_json()
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).values(is_active=True))
    await PostgresSessionStore(factory, run_timeout_seconds=300).finish_run(
        owner(),
        FinishRunCommand(
            run_id=run,
            status=RunStatus.INTERRUPTED,
            model_step_count=1,
            tool_call_count=1,
            failure_category=FailureCategory.INTERRUPTED,
        ),
    )
    restored = await PostgresStepStore(factory).read(owner(), run)
    assert restored.items[1].status == "interrupted" and restored.items[1].error == "interrupted"
    with pytest.raises(SessionStoreError):
        await repo.record(owner(), run, event(tool=True, done=True))


@pytest.mark.parametrize("downgrade", ["editor", "revoked"])
async def test_managed_refund_steps_are_observable_only_to_current_manager(
    factory: async_sessionmaker[AsyncSession],
    downgrade: str,
) -> None:
    from ecommerce_agent.execution.projection import safe_tool, tool_output
    from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess

    run, repo = await started(factory), PostgresStepStore(factory)
    refund_id = str(uuid4())
    call = ToolCallRequest(
        tool_call_id="refund",
        name="get_managed_refund",
        arguments={"refund_id": refund_id, "order_no": None},
    )
    display = tool_output(
        call,
        ToolSuccess(
            tool_call_id="refund",
            tool_name=call.name,
            output={
                "refund_id": refund_id,
                "case_id": str(uuid4()),
                "order_no": "ORDER-1",
                "amount_minor": 12900,
                "currency": "CNY",
                "state": "review",
                "case_status": "review",
                "order_status": "refund_pending",
                "submitted": True,
                "recovery_available": True,
                "requires_confirmation": True,
            },
        ),
    )
    running = StepEvent(
        sequence=2,
        model_step=1,
        kind="tool",
        tool_name=safe_tool(call.name),
        status="running",
        display=StepDisplay(input=display.input),
    )
    await repo.record(owner(), run, running)
    await repo.record(
        owner(),
        run,
        running.model_copy(update={"status": "succeeded", "duration_ms": 1, "display": display}),
    )
    visible = await repo.read(owner(), run)
    assert visible.items[0].tool_name == "get_managed_refund"
    assert visible.items[0].display.output
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow).values(
                role="catalog_editor" if downgrade == "editor" else "catalog_manager",
                is_active=downgrade != "revoked",
            )
        )
    hidden = await repo.read(owner(), run)
    assert not hidden.items and refund_id not in hidden.model_dump_json()


async def test_bounded_pages_and_cascade_retention(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    run, repo = await started(factory), PostgresStepStore(factory)
    for index in range(1, 23):
        await repo.record(owner(), run, event(index))
        await repo.record(owner(), run, event(index, done=True))
    first = await repo.read(owner(), run)
    assert len(first.items) == 20 and first.has_more and first.next_after == 39
    second = await repo.read(owner(), run, first.next_after)
    assert len(second.items) == 2 and not second.has_more and second.next_after is None
    async with factory() as session:
        content_bytes = await session.scalar(
            select(AgentRunRow.step_content_bytes).where(AgentRunRow.id == run)
        )
        assert content_bytes is not None and content_bytes > 0
    async with factory.begin() as session:
        await session.execute(
            delete(AgentSessionRow).where(AgentSessionRow.customer_id == owner().customer_id)
        )
    with pytest.raises(SessionStoreError):
        await repo.read(owner(), run)


async def test_claim_cancel_deadline_and_immutable_events(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    store, repo = PostgresSessionStore(factory, run_timeout_seconds=300), PostgresStepStore(factory)
    result = await store.begin_run(replace(command(owner()), durable_message="query"))
    run = result.run.run_id
    for token in (None, uuid4()):
        with pytest.raises(SessionStoreError):
            await repo.record(owner(), run, event(), token)
    claim = await store.claim_next()
    assert claim is not None
    await repo.record(owner(), run, event(), claim.claim_token)
    for bad in (event(2), event().model_copy(update={"display": StepDisplay()})):
        with pytest.raises(SessionStoreError):
            await repo.record(owner(), run, bad, claim.claim_token)
    await repo.record(owner(), run, event(done=True), claim.claim_token)
    with pytest.raises(SessionStoreError):
        await repo.record(
            owner(),
            run,
            event(done=True).model_copy(update={"duration_ms": 999}),
            claim.claim_token,
        )
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow).where(AgentRunRow.id == run).values(cancel_requested=True)
        )
    with pytest.raises(SessionStoreError):
        await repo.record(owner(), run, event(2), claim.claim_token)
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run)
            .values(
                cancel_requested=False,
                started_at=datetime.now(UTC) - timedelta(minutes=2),
                created_at=datetime.now(UTC) - timedelta(minutes=3),
                execution_deadline_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    with pytest.raises(SessionStoreError):
        await repo.record(owner(), run, event(2), claim.claim_token)
    assert (await repo.read(owner(), run)).run_status == "interrupted"


async def test_byte_budget_pages_advance_and_all_ownership_axes_are_checked(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    run, repo = await started(factory), PostgresStepStore(factory)
    large = StepDisplay(
        input=(
            DisplayField(key="user_message", value="中" * 2000),
            DisplayField(key="description", value="文" * 2000),
        )
    )
    for n in range(1, 28):
        await repo.record(owner(), run, event(n).model_copy(update={"display": large}))
        await repo.record(owner(), run, event(n, done=True).model_copy(update={"display": large}))
    after, truncated = 0, False
    sequences: list[int] = []
    while True:
        page = await repo.read(owner(), run, after)
        assert len(page.model_dump_json().encode()) <= 65536
        sequences.extend(item.sequence for item in page.items)
        truncated |= any(item.display.truncated for item in page.items)
        if not page.has_more:
            break
        assert page.next_after is not None and page.next_after > after
        after = page.next_after
    assert sequences == list(range(1, 54, 2)) and truncated
    async with factory() as session:
        count = await session.scalar(
            select(AgentRunRow.step_content_bytes).where(AgentRunRow.id == run)
        )
        assert count is not None and 0 < count <= 262144
    for foreign in (
        SessionOwner(uuid4(), owner().customer_id, owner().subject),
        SessionOwner(owner().tenant_id, uuid4(), owner().subject),
        SessionOwner(owner().tenant_id, owner().customer_id, "other"),
    ):
        with pytest.raises(SessionStoreError):
            await repo.read(foreign, run)
        with pytest.raises(SessionStoreError):
            await repo.record(foreign, run, event(28))


async def test_manager_downgrade_filters_dispatch_but_preserves_catalog(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    run, repo = await started(factory), PostgresStepStore(factory)
    for e in (
        event(),
        event(done=True),
        event(tool=True),
        event(tool=True, done=True),
        event(2),
        event(2, done=True),
    ):
        await repo.record(owner(), run, e)
    await repo.record(
        owner(), run, event(2, tool=True).model_copy(update={"tool_name": "propose_order_dispatch"})
    )
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).values(role="catalog_editor"))
    page = await repo.read(owner(), run)
    assert page.access_role == "catalog_editor"
    assert [item.sequence for item in page.items] == [1, 2, 3]


async def test_expired_unclaimed_durable_run_matches_queue_expiration(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    store, repo = PostgresSessionStore(factory, run_timeout_seconds=300), PostgresStepStore(factory)
    run = (await store.begin_run(replace(command(owner()), durable_message="query"))).run.run_id
    now = datetime.now(UTC)
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run)
            .values(
                created_at=now - timedelta(minutes=3),
                started_at=now - timedelta(minutes=2),
                execution_deadline_at=now - timedelta(seconds=1),
            )
        )
    page = await repo.read(owner(), run)
    assert page.run_status == "interrupted" and not page.items
    assert await store.claim_next() is None
    assert (await repo.read(owner(), run)).run_status == "interrupted"
