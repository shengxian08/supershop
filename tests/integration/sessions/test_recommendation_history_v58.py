"""Focused owned-history SQL coverage; execution belongs to the independent final gate."""
from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.models import StartedRun
from tests.agent.runtime.test_historical_explanation_v58 import SNAPSHOTS
from tests.integration.sessions.test_recommendation_memory import complete
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.unit.sessions.test_recommendation_memory import snapshot, task_of

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_owned_history_survives_immediate_and_queued_starts(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    other = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    try:
        first = await store.begin_run(replace(command(owner), task_mode='shopping'))
        assert isinstance(first, StartedRun)
        old = snapshot()
        old = old.model_copy(update={'blocks': tuple(
            TaskOutcomeBlock(data=b.data.model_copy(update={
                'constraints': {'category': 'daily', 'currency': 'CNY', 'max_price_minor': 13000},
                'recommendation_count_mode': 'specified', 'requested_recommendation_count': 1,
            })) if isinstance(b, TaskOutcomeBlock) else b for b in old.blocks)})
        await complete(store, owner, first, old)

        second = await store.begin_run(replace(command(owner, session_id=first.run.session_id),
                                                task_mode='shopping'))
        assert isinstance(second, StartedRun)
        assert len(second.recommendation_history) == 1
        latest = snapshot()
        latest = latest.model_copy(update={'blocks': tuple(
            TaskOutcomeBlock(data=b.data.model_copy(update={
                'constraints': {'category': 'daily', 'currency': 'CNY', 'exclude_terms': []},
                'recommendation_count_mode': 'unlimited',
            })) if isinstance(b, TaskOutcomeBlock) else b for b in latest.blocks)})
        await complete(store, owner, second, latest)

        compare = await store.begin_run(replace(command(owner, session_id=first.run.session_id),
                                                 task_mode='shopping'))
        assert isinstance(compare, StartedRun)
        await complete(store, owner, compare, Presentation(blocks=(TaskOutcomeBlock(
            data=TaskOutcome(
            task_mode='shopping', intent='compare', outcome='verified',
            constraints={'category': 'daily', 'currency': 'CNY', 'exclude_terms': []},
            recommendation_count_mode='unlimited',
        )),)))

        foreign = await store.begin_run(replace(command(other), task_mode='shopping'))
        isolated = await store.begin_run(replace(command(owner), task_mode='shopping'))
        assert isinstance(foreign, StartedRun) and isinstance(isolated, StartedRun)
        assert not foreign.recommendation_history and not isolated.recommendation_history
        await complete(store, other, foreign, snapshot())
        await complete(store, owner, isolated, snapshot())

        immediate = await store.begin_run(replace(
            command(owner, session_id=first.run.session_id), task_mode='shopping'))
        assert isinstance(immediate, StartedRun)
        assert tuple(task_of(p).recommendation_source_run_id for p in
                     immediate.recommendation_history) == (second.run.run_id, first.run.run_id)
        assert immediate.previous_recommendation is not None
        assert task_of(immediate.previous_recommendation).recommendation_source_run_id == (
            second.run.run_id)
        assert immediate.references.recommendation_count_mode == 'unlimited'
        assert 'max_price_minor' not in (immediate.references.selected_constraints or {})
        # A source-less explanation is not a new recommendation snapshot.
        await complete(store, owner, immediate, Presentation(blocks=(TaskOutcomeBlock(
            data=TaskOutcome(
            task_mode='shopping', intent='explain_recommendation', outcome='unknown',
            constraints={'category': 'daily', 'currency': 'CNY', 'exclude_terms': []},
            recommendation_count_mode='unlimited',
        )),)))
        queued = await store.begin_run(replace(
            command(owner, session_id=first.run.session_id), task_mode='shopping',
            durable_message='Explain the saved history.'))
        assert isinstance(queued, StartedRun)
        claimed = await store.claim_next()
        assert claimed is not None
        assert claimed.started.recommendation_history == queued.recommendation_history
        assert claimed.started.previous_recommendation == queued.previous_recommendation
        assert len(queued.recommendation_history) == 2
        assert claimed.started.references.recommendation_count_mode == 'unlimited'
        assert claimed.started.references.recommendation_source_run_id == second.run.run_id
        assert 'max_price_minor' not in (claimed.started.references.selected_constraints or {})
    finally:
        await engine.dispose()


@pytest.mark.parametrize('legacy', [False, True], ids=['modern_stamped', 'legacy_source_missing'])
async def test_historical_display_source_round_trips_immediate_and_queued_entries(
    migrated_postgres_url: str, legacy: bool,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        first = await store.begin_run(replace(command(owner), task_mode='shopping'))
        assert isinstance(first, StartedRun)
        # Modern data comes from recorded typed V2 outputs, restamped to the
        # containing test run; the independent legacy case keeps the exact raw helper.
        first_saved = snapshot() if legacy else SNAPSHOTS[3].model_copy(update={
            'blocks': tuple(TaskOutcomeBlock(data=b.data.model_copy(update={
                'recommendation_source_run_id': first.run.run_id, 'intent': 'recommend',
            })) if isinstance(b, TaskOutcomeBlock) else b for b in SNAPSHOTS[3].blocks)})
        await complete(store, owner, first, first_saved)
        second = await store.begin_run(replace(
            command(owner, session_id=first.run.session_id), task_mode='shopping'))
        assert isinstance(second, StartedRun)
        latest = snapshot()
        latest = latest.model_copy(update={'blocks': tuple(
            TaskOutcomeBlock(data=b.data.model_copy(update={
                'constraints': {'category': 'daily', 'exclude_terms': []},
                'recommendation_count_mode': 'unlimited',
            })) if isinstance(b, TaskOutcomeBlock) else b for b in latest.blocks)})
        if not legacy:
            latest = SNAPSHOTS[4].model_copy(update={'blocks': tuple(
                TaskOutcomeBlock(data=b.data.model_copy(update={
                    'recommendation_source_run_id': second.run.run_id,
                })) if isinstance(b, TaskOutcomeBlock) else b for b in SNAPSHOTS[4].blocks)})
        await complete(store, owner, second, latest)
        explanation = await store.begin_run(replace(
            command(owner, session_id=first.run.session_id), task_mode='shopping'))
        assert isinstance(explanation, StartedRun)
        old = next(p for p in explanation.recommendation_history
                   if task_of(p).recommendation_source_run_id == first.run.run_id)
        explained = Presentation(blocks=(TaskOutcomeBlock(data=task_of(old).model_copy(update={
            'intent': 'explain_recommendation',
            'constraints': {'category': 'daily', 'exclude_terms': []},
            'recommendation_count_mode': 'unlimited', 'requested_recommendation_count': None,
        })),))
        await complete(store, owner, explanation, explained)
        immediate = await store.begin_run(replace(
            command(owner, session_id=first.run.session_id), task_mode='shopping'))
        assert isinstance(immediate, StartedRun)
        assert immediate.references.displayed_recommendation_source_run_id == first.run.run_id
        assert immediate.references.recommendation_source_run_id == second.run.run_id
        assert immediate.references.candidate_product_ids == tuple(
            r.product_id for r in task_of(old).recommendations)
        assert immediate.references.recommendation_count_mode == 'unlimited'
        assert 'max_price_minor' not in (immediate.references.selected_constraints or {})
        assert old in immediate.recommendation_history
        await complete(store, owner, immediate, Presentation(blocks=(TaskOutcomeBlock(
            data=TaskOutcome(
            task_mode='shopping', intent='explain_recommendation', outcome='unknown',
            constraints={'category': 'daily', 'exclude_terms': []},
            recommendation_count_mode='unlimited',
        )),)))
        queued = await store.begin_run(replace(
            command(owner, session_id=first.run.session_id), task_mode='shopping',
            durable_message='Continue with the displayed recommendation.'))
        assert isinstance(queued, StartedRun)
        claimed = await store.claim_next()
        assert claimed is not None
        assert claimed.started.references == queued.references
        assert claimed.started.references.displayed_recommendation_source_run_id == first.run.run_id
        assert claimed.started.references.recommendation_source_run_id == second.run.run_id
        assert old in claimed.started.recommendation_history
        assert claimed.started.previous_recommendation is not None
        assert task_of(claimed.started.previous_recommendation).recommendation_source_run_id == (
            second.run.run_id)
    finally:
        await engine.dispose()
