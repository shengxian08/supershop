"""Canonical latest/display separation at successful explanation persistence."""
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.models import SessionOwner
from ecommerce_agent.sessions.reference_projection import project_references
from tests.agent.runtime.test_historical_explanation_v58 import (
    SNAPSHOTS,
    T4,
    T5,
    current_references,
)

OWNER = SessionOwner(UUID(int=1), UUID(int=2), 'owned')
SESSION = UUID(int=3)


def explanation() -> Presentation:
    return Presentation(blocks=(TaskOutcomeBlock(data=T4.model_copy(update={
        'intent': 'explain_recommendation', 'constraints': T5.constraints,
        'recommendation_count_mode': 'unlimited', 'requested_recommendation_count': None,
    })),))


def source_missing(presentation: Presentation) -> Presentation:
    return presentation.model_copy(update={'blocks': tuple(
        b.model_copy(update={'data': b.data.model_copy(update={
            'recommendation_source_run_id': None})})
        if isinstance(b, TaskOutcomeBlock) else b for b in presentation.blocks)})


def saved_row(source: UUID | None, presentation: Presentation) -> SimpleNamespace:
    return SimpleNamespace(id=source, presentation=presentation.model_dump(mode='json'),
                           content='saved')


class SavedRows:
    def __init__(self, rows: tuple[SimpleNamespace, ...]) -> None:
        self.rows = rows
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> Any:
        self.statements.append(statement)
        return self.rows


def test_explanation_cannot_resurrect_unavailable_latest_but_keeps_its_display() -> None:
    previous = current_references().model_copy(update={'recommendation_source_run_id': None})
    result = project_references(previous, explanation())
    assert result.recommendation_source_run_id is None
    assert result.displayed_recommendation_source_run_id == T4.recommendation_source_run_id
    assert result.candidate_product_ids == tuple(r.product_id for r in T4.recommendations)
    assert result.recommendation_count_mode == 'unlimited'
    assert 'max_price_minor' not in (result.selected_constraints or {})


def test_admission_latest_repair_preserves_explicit_historical_display_candidates() -> None:
    previous = current_references().model_copy(update={
        'recommendation_source_run_id': None,
        'displayed_recommendation_source_run_id': T4.recommendation_source_run_id,
        'candidate_product_ids': tuple(r.product_id for r in T4.recommendations),
    })
    result = PostgresSessionStore._bind_recommendation_source(previous, SNAPSHOTS[4])
    assert result.recommendation_source_run_id == T5.recommendation_source_run_id
    assert result.displayed_recommendation_source_run_id == T4.recommendation_source_run_id
    assert result.candidate_product_ids == previous.candidate_product_ids
    assert result.selected_constraints == previous.selected_constraints


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [False, True])
async def test_finish_projects_against_owned_latest_for_modern_and_recovered_legacy(
    legacy: bool,
) -> None:
    first, second = SNAPSHOTS[3], SNAPSHOTS[4]
    if legacy:
        first, second = source_missing(first), source_missing(second)
    canonical = project_references(project_references(SessionReferences(), first), second)
    database = SavedRows((saved_row(T5.recommendation_source_run_id, second),
                          saved_row(T4.recommendation_source_run_id, first)))
    store = PostgresSessionStore(None, run_timeout_seconds=30)  # type: ignore[arg-type]
    result = await store._finished_references(
        database, OWNER, SESSION, canonical, explanation())  # type: ignore[arg-type]
    assert result.recommendation_source_run_id == T5.recommendation_source_run_id
    assert result.displayed_recommendation_source_run_id == T4.recommendation_source_run_id
    assert result.candidate_product_ids == tuple(r.product_id for r in T4.recommendations)
    assert result.recommendation_count_mode == 'unlimited'
    assert 'max_price_minor' not in (result.selected_constraints or {})
    assert len(database.statements) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['unknown', 'failed'])
async def test_newest_unavailable_attempt_blocks_resurrection_during_finish(outcome: str) -> None:
    unavailable = SNAPSHOTS[4].model_copy(update={'blocks': (TaskOutcomeBlock(data=T5.model_copy(
        update={'outcome': outcome, 'recommendations': (), 'facts': (),
                'recommendation_source_run_id': None})),)})
    database = SavedRows((saved_row(UUID(int=999), unavailable),
                          saved_row(T4.recommendation_source_run_id, SNAPSHOTS[3])))
    store = PostgresSessionStore(None, run_timeout_seconds=30)  # type: ignore[arg-type]
    result = await store._finished_references(
        database, OWNER, SESSION, current_references(), explanation())  # type: ignore[arg-type]
    assert result.recommendation_source_run_id is None
    assert result.displayed_recommendation_source_run_id == T4.recommendation_source_run_id
    assert result.candidate_product_ids == tuple(r.product_id for r in T4.recommendations)
    assert result.recommendation_count_mode == 'unlimited'
    assert len(database.statements) == 1  # No pointer lookup behind the newer unavailable attempt.


@pytest.mark.asyncio
async def test_finish_latest_repair_does_not_overwrite_an_existing_explicit_display() -> None:
    previous = current_references().model_copy(update={
        'recommendation_source_run_id': None,
        'displayed_recommendation_source_run_id': T4.recommendation_source_run_id,
        'candidate_product_ids': tuple(r.product_id for r in T4.recommendations),
    })
    unknown = Presentation(blocks=(TaskOutcomeBlock(data=T4.model_copy(update={
        'intent': 'explain_recommendation', 'outcome': 'unknown',
        'recommendations': (), 'facts': (),
        'recommendation_source_run_id': None, 'constraints': T5.constraints,
        'recommendation_count_mode': 'unlimited', 'requested_recommendation_count': None,
    })),))
    database = SavedRows((saved_row(T5.recommendation_source_run_id, SNAPSHOTS[4]),))
    store = PostgresSessionStore(None, run_timeout_seconds=30)  # type: ignore[arg-type]
    result = await store._finished_references(
        database, OWNER, SESSION, previous, unknown)  # type: ignore[arg-type]
    assert result.recommendation_source_run_id == T5.recommendation_source_run_id
    assert result.displayed_recommendation_source_run_id == (
        previous.displayed_recommendation_source_run_id)
    assert result.candidate_product_ids == previous.candidate_product_ids
    assert result.selected_constraints == previous.selected_constraints


@pytest.mark.asyncio
async def test_non_explanation_finish_does_not_read_recommendation_memory() -> None:
    database = SavedRows(())
    store = PostgresSessionStore(None, run_timeout_seconds=30)  # type: ignore[arg-type]
    result = await store._finished_references(
        database, OWNER, SESSION, SessionReferences(), SNAPSHOTS[4])  # type: ignore[arg-type]
    assert result == project_references(SessionReferences(), SNAPSHOTS[4])
    assert not database.statements
