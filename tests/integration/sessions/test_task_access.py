from dataclasses import replace

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.models import ExistingRun, FailureCategory, RunStatus, StartedRun
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_merchant_revoked_before_terminal_commit_cannot_save_private_success(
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
                    "INSERT INTO catalog_memberships"
                    "(tenant_id,customer_id,actor_subject,role,is_active) "
                    "VALUES (:tenant,:customer,:subject,'catalog_manager',true)"
                ),
                values,
            )
        request = replace(command(owner), task_mode="merchant_ops")
        started = await store.begin_run(request)
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE catalog_memberships SET is_active=false "
                    "WHERE tenant_id=:tenant AND customer_id=:customer AND actor_subject=:subject"
                ),
                values,
            )
        terminal = await store.finish_run(
            owner, success(started.run.run_id, "public request", "private-sentinel")
        )
        assert (
            terminal.status is RunStatus.FAILED
            and terminal.failure_category is FailureCategory.TASK_ACCESS_DENIED
        )
        assert not (await store.list_turns(owner, started.run.session_id)).turns
    finally:
        await engine.dispose()


async def test_revoked_merchant_result_is_hidden_from_replay_history_and_memory(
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
                    "INSERT INTO catalog_memberships"
                    "(tenant_id,customer_id,actor_subject,role,is_active) "
                    "VALUES (:tenant,:customer,:subject,'catalog_manager',true)"
                ),
                values,
            )
        request = replace(command(owner), task_mode="merchant_ops")
        started = await store.begin_run(request)
        secret = "private-draft-price-sentinel"
        snapshot = Presentation(
            blocks=(
                TaskOutcomeBlock(
                    data=TaskOutcome(
                        task_mode="merchant_ops",
                        outcome="unknown",
                        constraints={"query": secret},
                        subtasks=(secret,),
                    )
                ),
            )
        )
        await store.finish_run(
            owner,
            replace(
                success(started.run.run_id, "prepare content", secret),
                presentation=snapshot,
            ),
        )
        assert (await store.list_turns(owner, started.run.session_id)).turns[0].messages[
            1
        ] == secret
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE catalog_memberships SET is_active=false "
                    "WHERE tenant_id=:tenant AND customer_id=:customer AND actor_subject=:subject"
                ),
                values,
            )
        replay = await store.begin_run(request)
        assert isinstance(replay, ExistingRun)
        assert replay.answer is not None and secret not in replay.answer
        assert replay.presentation is None
        page = await store.list_turns(owner, started.run.session_id)
        assert secret not in page.turns[0].messages[1] and page.turns[0].presentation is None
        assert secret not in str((await store.get_session(owner, started.run.session_id)).history)
        next_run = await store.begin_run(command(owner, session_id=started.run.session_id))
        assert isinstance(next_run, StartedRun)
        assert secret not in str(next_run.history)
        assert next_run.references.selected_task is None
        assert next_run.references.selected_constraints is None
    finally:
        await engine.dispose()
