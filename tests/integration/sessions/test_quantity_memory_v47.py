"""Quantity preferences survive the PostgreSQL session store boundary."""

from dataclasses import replace
from typing import Literal

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.models import StartedRun
from tests.integration.sessions.test_recommendation_memory import complete
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.unit.sessions.test_recommendation_memory import snapshot, task_of

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def quantity_snapshot(
    mode: Literal["default", "specified", "unlimited"],
    count: int | None = None,
    *,
    max_price_minor: int = 20000,
) -> Presentation:
    saved = snapshot()
    task = TaskOutcome.model_validate(
        {
            **task_of(saved).model_dump(mode="json"),
            "constraints": {"currency": "CNY", "max_price_minor": max_price_minor},
            "recommendation_count_mode": mode,
            "requested_recommendation_count": count,
        }
    )
    return saved.model_copy(update={"blocks": (*saved.blocks[:-1], TaskOutcomeBlock(data=task))})


async def test_specified_quantity_survives_budget_change_restart_and_durable_claim(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    try:
        original = await store.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(original, StartedRun)
        await complete(store, owner, original, quantity_snapshot("specified", 2))

        updating = await store.begin_run(
            replace(command(owner, session_id=original.run.session_id), task_mode="shopping")
        )
        assert isinstance(updating, StartedRun)
        assert updating.references.recommendation_count_mode == "specified"
        assert updating.references.requested_recommendation_count == 2
        await complete(
            store,
            owner,
            updating,
            quantity_snapshot("specified", 2, max_price_minor=30000),
        )

        restarted = PostgresSessionStore(factory, run_timeout_seconds=30)
        durable = await restarted.begin_run(
            replace(
                command(owner, session_id=original.run.session_id),
                task_mode="shopping",
                durable_message="Explain the current recommendations.",
            )
        )
        assert isinstance(durable, StartedRun)
        assert durable.references.recommendation_count_mode == "specified"
        assert durable.references.requested_recommendation_count == 2
        assert durable.references.selected_constraints == {
            "currency": "CNY",
            "max_price_minor": 30000,
        }
        assert durable.previous_recommendation is not None
        remembered = task_of(durable.previous_recommendation)
        assert remembered.recommendation_count_mode == "specified"
        assert remembered.requested_recommendation_count == 2
        assert remembered.constraints["max_price_minor"] == 30000

        claimed = await restarted.claim_next()
        assert claimed is not None
        assert claimed.started.run.run_id == durable.run.run_id
        assert claimed.started.references == durable.references
        assert claimed.started.previous_recommendation == durable.previous_recommendation
    finally:
        await engine.dispose()


async def test_unlimited_and_default_clear_old_quantity_after_serialization_and_restore(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    try:
        current = await store.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(current, StartedRun)
        modes: tuple[Literal["unlimited", "default"], ...] = ("unlimited", "default")
        for mode in modes:
            await complete(store, owner, current, quantity_snapshot("specified", 2))
            changing = await store.begin_run(
                replace(command(owner, session_id=current.run.session_id), task_mode="shopping")
            )
            assert isinstance(changing, StartedRun)
            assert changing.references.recommendation_count_mode == "specified"
            assert changing.references.requested_recommendation_count == 2
            await complete(store, owner, changing, quantity_snapshot(mode))

            store = PostgresSessionStore(factory, run_timeout_seconds=30)
            restored = await store.begin_run(
                replace(command(owner, session_id=current.run.session_id), task_mode="shopping")
            )
            assert isinstance(restored, StartedRun)
            assert restored.references.recommendation_count_mode == mode
            assert restored.references.requested_recommendation_count is None
            assert "requested_recommendation_count" not in restored.references.model_dump()
            assert restored.previous_recommendation is not None
            remembered = task_of(restored.previous_recommendation)
            assert remembered.recommendation_count_mode == mode
            assert remembered.requested_recommendation_count is None
            assert "requested_recommendation_count" not in remembered.model_dump()
            current = restored
    finally:
        await engine.dispose()


async def test_legacy_json_without_quantity_fields_loads_and_preserves_modern_quantity(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    quantity_fields = {"recommendation_count_mode", "requested_recommendation_count"}
    try:
        legacy = snapshot()
        assert quantity_fields.isdisjoint(task_of(legacy).model_dump())
        original = await store.begin_run(replace(command(owner), task_mode="shopping"))
        assert isinstance(original, StartedRun)
        assert original.references.recommendation_count_mode is None
        assert original.references.requested_recommendation_count is None
        assert quantity_fields.isdisjoint(original.references.model_dump())
        await complete(store, owner, original, legacy)

        restarted = PostgresSessionStore(factory, run_timeout_seconds=30)
        restored_legacy = await restarted.begin_run(
            replace(command(owner, session_id=original.run.session_id), task_mode="shopping")
        )
        assert isinstance(restored_legacy, StartedRun)
        assert restored_legacy.references.recommendation_count_mode is None
        assert restored_legacy.references.requested_recommendation_count is None
        assert restored_legacy.previous_recommendation is not None
        assert quantity_fields.isdisjoint(
            task_of(restored_legacy.previous_recommendation).model_dump()
        )
        await complete(restarted, owner, restored_legacy, quantity_snapshot("specified", 2))

        older_writer = await restarted.begin_run(
            replace(command(owner, session_id=original.run.session_id), task_mode="shopping")
        )
        assert isinstance(older_writer, StartedRun)
        legacy_budget = Presentation(
            blocks=(
                TaskOutcomeBlock(
                    data=TaskOutcome(
                        task_mode="shopping",
                        outcome="verified",
                        intent="revise_recommendation",
                        constraints={"currency": "CNY", "max_price_minor": 30000},
                    )
                ),
            )
        )
        assert quantity_fields.isdisjoint(task_of(legacy_budget).model_dump())
        await complete(restarted, owner, older_writer, legacy_budget)

        restarted = PostgresSessionStore(factory, run_timeout_seconds=30)
        following = await restarted.begin_run(
            replace(command(owner, session_id=original.run.session_id), task_mode="shopping")
        )
        assert isinstance(following, StartedRun)
        assert following.references.recommendation_count_mode == "specified"
        assert following.references.requested_recommendation_count == 2
        assert following.references.selected_constraints == {
            "currency": "CNY",
            "max_price_minor": 30000,
        }
    finally:
        await engine.dispose()
