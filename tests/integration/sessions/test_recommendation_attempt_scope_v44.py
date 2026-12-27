"""Newest unavailable recommendations cannot bind an older set after restart."""
from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.models import StartedRun
from tests.integration.sessions.test_recommendation_memory import complete
from tests.integration.sessions.test_session_store import command, seed_owner
from tests.unit.sessions.test_recommendation_memory import snapshot

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize('scope', ['recommendations', 'constraints', None])
async def test_unavailable_attempt_and_constraint_only_explanation_restore_different_sources(
    migrated_postgres_url: str, scope: str | None,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    try:
        initial = await store.begin_run(replace(command(owner), task_mode='shopping'))
        assert isinstance(initial, StartedRun)
        await complete(store, owner, initial, snapshot())
        attempt = await store.begin_run(replace(command(owner, session_id=initial.run.session_id),
                                                task_mode='shopping'))
        assert isinstance(attempt, StartedRun)
        assert attempt.previous_recommendation is not None
        unknown_fields: dict[str, object] = {
            'task_mode': 'shopping', 'intent': 'revise_recommendation', 'outcome': 'unknown',
            'answer_origin': 'fallback', 'summary': 'Unavailable set',
            'constraints': {'max_price_minor': 20000},
        }
        if scope is not None:
            unknown_fields['answer_scope'] = scope
        unknown = TaskOutcome.model_validate(unknown_fields)
        await complete(store, owner, attempt,
                       Presentation(blocks=(TaskOutcomeBlock(data=unknown),)))
        restarted = PostgresSessionStore(factory, run_timeout_seconds=30)
        following = await restarted.begin_run(replace(
            command(owner, session_id=initial.run.session_id), task_mode='shopping'))
        assert isinstance(following, StartedRun)
        assert (following.previous_recommendation is not None) is (scope == 'constraints')
        assert following.references.recommendation_source_run_id == (
            initial.run.run_id if scope == 'constraints' else None)
        await complete(restarted, owner, following, Presentation(blocks=(TaskOutcomeBlock(
            data=TaskOutcome(task_mode='shopping', intent='explain_recommendation',
                             outcome='unknown'),
        ),)))
    finally:
        await engine.dispose()
