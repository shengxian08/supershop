"""An unsuccessful recommendation must show the facts promised in its body."""
import pytest

from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from tests.agent.runtime.test_default_count_v47 import _answer, _run, _search_call


@pytest.mark.asyncio
async def test_spent_correction_renders_its_bounded_observed_facts_without_new_cards() -> None:
    result, provider, tool = await _run([
        _search_call(), _answer((0, 1)), _answer((0, 1)), _answer((0, 1, 2)),
    ])
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == 'unknown' and not task.recommendations
    assert task.facts and len(task.facts) <= 6
    for fact in task.facts:
        assert fact.subject is not None and fact.label is not None
        assert fact.display_value is not None
        assert fact.subject in result.answer
        assert fact.label in result.answer
        assert fact.display_value in result.answer
    assert len(provider.requests) == 3 and len(tool.calls) == 1
