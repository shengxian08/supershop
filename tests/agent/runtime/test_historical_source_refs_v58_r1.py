"""V58-R1: neutral prose cannot hide evidence from an undeclared historical source."""
import json
from typing import Any

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.sessions.reference_projection import project_references
from tests.agent.runtime.test_historical_explanation_v58 import (
    T4,
    T5,
    current_references,
    derived_answer,
    explain,
)


def missing_source_answer(shape: str = 'partial') -> str:
    """Exact reviewer P2 input for partial; other shapes are controlled direct contrasts."""
    wire: dict[str, Any] = json.loads(derived_answer())
    wire['dialogue'].pop('explanation_source_run_id')
    wire['content'] = '以下按那份清单原顺序说明当时的选择。'
    if shape == 'single':
        wire['recommendations'] = wire['recommendations'][:1]
    elif shape == 'equal':
        # Same latest IDs and count, but one choice cites another source's exact refs.
        wire['recommendations'] = [r.model_dump(mode='json') for r in T5.recommendations]
        wire['recommendations'][0]['fact_refs'] = [
            r.model_dump(mode='json') for r in T4.recommendations[0].fact_refs]
    return json.dumps(wire, ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize('shape', ['partial', 'single', 'equal'])
async def test_unselected_old_refs_require_source_then_clarify_without_latest_replay(
    shape: str,
) -> None:
    content = missing_source_answer(shape)
    result, provider = await explain(content, content)
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert 'explanation_source_run_id' in str(provider.requests[1])
    assert task is not None and task.outcome == 'unknown' and task.issues
    assert not task.recommendations and task.recommendation_source_run_id is None
    assert 'max_price_minor' not in task.constraints
    assert task.recommendation_count_mode == 'unlimited'
    assert task.requested_recommendation_count is None


@pytest.mark.asyncio
async def test_stale_refs_can_be_resolved_by_the_one_explicit_source_correction() -> None:
    result, provider = await explain(missing_source_answer(), derived_answer())
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and task.outcome == 'verified' and not task.issues
    assert task.recommendation_source_run_id == T4.recommendation_source_run_id
    assert task.facts == T4.facts and len(task.recommendations) == 2
    assert 'max_price_minor' not in task.constraints
    assert task.recommendation_count_mode == 'unlimited'
    refs = project_references(current_references(), result.presentation)
    assert refs.recommendation_source_run_id == T5.recommendation_source_run_id
    assert refs.recommendation_count_mode == 'unlimited'
    assert 'max_price_minor' not in (refs.selected_constraints or {})


@pytest.mark.asyncio
@pytest.mark.parametrize('shape', ['missing_row', 'single'])
async def test_latest_source_consistent_refs_keep_ordinary_explanation_behavior(shape: str) -> None:
    wire = json.loads(missing_source_answer())
    wire['recommendations'] = [r.model_dump(mode='json') for r in T5.recommendations]
    wire['recommendations'] = wire['recommendations'][:1] if shape == 'single' else (
        wire['recommendations'][:-1])
    content = json.dumps(wire, ensure_ascii=False)
    result, provider = await explain(content, content, message='解释刚才这份推荐。')
    task = previous_outcome(result.presentation)
    assert task is not None and task.outcome == 'verified'
    assert task.recommendation_source_run_id == T5.recommendation_source_run_id
    assert len(provider.requests) == (1 if shape == 'single' else 2)
    assert task.answer_origin == ('grounded' if shape == 'single' else 'fallback')
    assert task.facts == T5.facts


@pytest.mark.asyncio
async def test_explicit_t4_keeps_its_safe_replay_when_supplied_refs_are_wrong() -> None:
    content = derived_answer(correct_refs=False)
    result, provider = await explain(content, content)
    task = previous_outcome(result.presentation)
    assert len(provider.requests) == 2
    assert task is not None and task.answer_origin == 'fallback' and task.issues
    assert task.recommendation_source_run_id == T4.recommendation_source_run_id
    assert task.recommendations == T4.recommendations and task.facts == T4.facts
    assert 'max_price_minor' not in task.constraints
    assert task.recommendation_count_mode == 'unlimited'
