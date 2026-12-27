# ruff: noqa: RUF001
from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.errors import SessionStoreError
from ecommerce_agent.sessions.models import FinishRunCommand, RunStatus, SessionOwner, StartedRun
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.unit.sessions.test_recommendation_memory import snapshot, task_of

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def complete(
    store: PostgresSessionStore,
    owner: SessionOwner,
    started: StartedRun,
    presentation: Presentation,
    *,
    text: str = "推荐如下",
) -> None:
    await store.finish_run(
        owner,
        FinishRunCommand(
            run_id=started.run.run_id,
            status=RunStatus.SUCCEEDED,
            model_step_count=1,
            tool_call_count=1,
            user_text="推荐",
            assistant_text=text,
            presentation=presentation,
        ),
    )


async def test_snapshot_survives_restart_and_durable_claim_and_is_owner_session_scoped(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    other = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    try:
        initial = await store.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(initial, StartedRun)
        assert initial.previous_recommendation is None
        saved = snapshot()
        await complete(store, owner, initial, saved)
        restarted = PostgresSessionStore(factory, run_timeout_seconds=30)
        durable = await restarted.begin_run(
            replace(
                command(owner, session_id=initial.run.session_id),
                task_mode="shopping",
                durable_message="为什么",
            )
        )
        assert isinstance(durable, StartedRun)
        assert durable.previous_recommendation is not None
        task = task_of(durable.previous_recommendation)
        assert task.recommendation_source_run_id == initial.run.run_id
        assert task.recommendations == task_of(saved).recommendations
        claimed = await restarted.claim_next()
        assert claimed is not None
        assert claimed.started.previous_recommendation == durable.previous_recommendation
        assert claimed.started.references.recommendation_source_run_id == initial.run.run_id
        fresh = await restarted.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(fresh, StartedRun) and fresh.previous_recommendation is None
        isolated = await restarted.begin_run(replace(command(other), task_mode="shopping"))
        assert isinstance(isolated, StartedRun) and isolated.previous_recommendation is None
        for foreign in (other, replace(owner, subject="foreign")):
            with pytest.raises(SessionStoreError):
                await restarted.begin_run(command(foreign, session_id=initial.run.session_id))
    finally:
        await engine.dispose()


async def test_legacy_names_recover_three_choices_and_explanation_pointer_cannot_cross_session(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        original = await store.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(original, StartedRun)
        saved = snapshot(legacy=True)
        await complete(
            store,
            owner,
            original,
            saved,
            text="推荐这三款：\n- 耳机型号2：适合\n- 耳机型号0：适合\n- 耳机型号4：适合",
        )
        next_run = await store.begin_run(
            replace(command(owner, session_id=original.run.session_id), task_mode="shopping")
        )
        assert isinstance(next_run, StartedRun)
        recovered = next_run.previous_recommendation
        assert recovered is not None
        assert len(task_of(recovered).recommendations) == 3
        assert task_of(recovered).recommendation_source_run_id == original.run.run_id
        assert next_run.references.candidate_product_ids == tuple(
            r.product_id for r in task_of(recovered).recommendations
        )
        # An explanation carrying a source ID from a different session is not authority.
        foreign = await store.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(foreign, StartedRun)
        task = task_of(recovered).model_copy(update={"intent": "explain_recommendation"})
        forged = recovered.model_copy(
            update={"blocks": (*recovered.blocks[:-1], TaskOutcomeBlock(data=task))}
        )
        await complete(store, owner, foreign, forged)
        followup = await store.begin_run(
            replace(command(owner, session_id=foreign.run.session_id), task_mode="shopping")
        )
        assert isinstance(followup, StartedRun)
        assert followup.previous_recommendation is None
    finally:
        await engine.dispose()


async def test_explanation_keeps_original_source_and_new_recommendation_refreshes_it(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        original = await store.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(original, StartedRun)
        saved = snapshot()
        task = task_of(saved).model_copy(update={
            "recommendation_source_run_id": original.run.run_id,
        })
        saved = saved.model_copy(update={
            "blocks": (*saved.blocks[:-1], TaskOutcomeBlock(data=task)),
        })
        await complete(store, owner, original, saved)
        explaining = await store.begin_run(replace(command(owner,
            session_id=original.run.session_id), task_mode="shopping"))
        assert isinstance(explaining, StartedRun)
        explanation = Presentation(blocks=(TaskOutcomeBlock(data=task.model_copy(update={
            "intent": "explain_recommendation",
        })),))
        await complete(store, owner, explaining, explanation)
        revising = await store.begin_run(replace(command(owner,
            session_id=original.run.session_id), task_mode="shopping"))
        assert isinstance(revising, StartedRun)
        assert revising.previous_recommendation == saved
        assert revising.references.recommendation_source_run_id == original.run.run_id
        revised = snapshot()
        new_task = task_of(revised).model_copy(update={
            "intent": "revise_recommendation",
            "recommendation_source_run_id": revising.run.run_id,
        })
        revised = revised.model_copy(update={
            "blocks": (*revised.blocks[:-1], TaskOutcomeBlock(data=new_task)),
        })
        await complete(store, owner, revising, revised)
        following = await store.begin_run(replace(command(owner,
            session_id=original.run.session_id), task_mode="shopping"))
        assert isinstance(following, StartedRun)
        assert following.previous_recommendation == revised
        assert following.references.recommendation_source_run_id == revising.run.run_id
    finally:
        await engine.dispose()
