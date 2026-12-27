from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import FailureCategory, FinishRunCommand, RunStatus, StartedRun
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.integration.sessions.test_store_hardening import success
from tests.unit.sessions.test_references import search

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_references_atomic_success_failure_restart_and_owner_isolation(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    other = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    product = uuid4()
    try:
        initial = await store.begin_run(command(owner))
        assert isinstance(initial, StartedRun)
        assert initial.references == SessionReferences()
        await store.finish_run(
            owner, replace(success(initial.run.run_id), presentation=search(product))
        )
        restarted = PostgresSessionStore(factory, run_timeout_seconds=30)
        session_id = initial.run.session_id
        next_run = await restarted.begin_run(command(owner, session_id=session_id))
        assert isinstance(next_run, StartedRun)
        assert next_run.references.product_ids == (product,)
        # Text claiming another identifier cannot update reference state on failure or success.
        await restarted.finish_run(
            owner,
            FinishRunCommand(
                run_id=next_run.run.run_id,
                status=RunStatus.FAILED,
                model_step_count=1,
                tool_call_count=1,
                failure_category=FailureCategory.MODEL_PROVIDER_FAILED,
            ),
        )
        no_presentation = await restarted.begin_run(command(owner, session_id=session_id))
        assert isinstance(no_presentation, StartedRun)
        assert no_presentation.references == next_run.references
        await restarted.finish_run(owner, success(no_presentation.run.run_id, answer=str(uuid4())))
        durable = await restarted.begin_run(
            replace(
                command(owner, session_id=session_id),
                durable_message="follow up",
            )
        )
        claimed = await restarted.claim_next()
        assert claimed is not None and claimed.started.run.run_id == durable.run.run_id
        assert claimed.started.references == next_run.references
        # Wrong fence cannot replace the references or completed turns.
        await restarted.finish_run(
            owner,
            replace(
                success(durable.run.run_id),
                presentation=search(uuid4()),
                claim_token=uuid4(),
            ),
        )
        await restarted.finish_run(
            owner,
            replace(
                success(durable.run.run_id),
                claim_token=claimed.claim_token,
            ),
        )
        final = await restarted.begin_run(command(owner, session_id=session_id))
        assert isinstance(final, StartedRun)
        assert final.references == next_run.references
        isolated = await restarted.begin_run(command(other))
        assert isinstance(isolated, StartedRun)
        assert isolated.references == SessionReferences()
        for foreign in (other, replace(owner, subject="other-subject")):
            with pytest.raises(SessionStoreError) as caught:
                await restarted.begin_run(command(foreign, session_id=session_id))
            assert caught.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND
    finally:
        await engine.dispose()
