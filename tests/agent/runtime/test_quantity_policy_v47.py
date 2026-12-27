"""Distinguish an unspecified default from a user's explicit unbounded count."""
# ruff: noqa: RUF001
import copy
from dataclasses import replace

import pytest

from ecommerce_agent.agent.models.contracts import ModelResponse, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_default_count_v47 import (
    CONSTRAINTS,
    OUTPUT,
    Search,
    _answer,
    _metadata,
    _search_call,
)
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime


def _refs(mode: str = 'specified', count: int | None = 2) -> SessionReferences:
    return SessionReferences.model_validate({'selected_task': 'shopping',
        'selected_constraints': CONSTRAINTS, 'recommendation_count_mode': mode,
        'requested_recommendation_count': count})


def _decision(message: str) -> DialogueDecision:
    decision = DialogueDecision(message, 'shopping', _refs(), shopping_v2=True)
    decision.activate_semantic_authority()
    return decision


def test_semantic_activation_preserves_verified_quantity_instead_of_erasing_it() -> None:
    decision = _decision('预算改为200元以内，继续推荐。')
    assert decision.requested_count == 2
    assert decision.count_mode == 'specified'


@pytest.mark.parametrize('mode', ['default', 'unlimited'])
def test_current_quoted_count_policy_can_reset_or_remove_a_previous_fixed_count(mode: str) -> None:
    message = '预算200元以内，恢复默认数量。' if mode == 'default' else '预算200元以内，数量不限。'
    decision = _decision(message)
    metadata = _metadata()
    metadata['count_mode'] = mode
    decision.validate_metadata(metadata)
    assert decision.count_mode == mode and decision.requested_count is None


def test_invalid_budget_after_count_change_rolls_back_the_entire_decision() -> None:
    decision = _decision('预算200元以内，数量不限。')
    metadata = _metadata({'max_price_minor': 19900})
    metadata['count_mode'] = 'unlimited'
    with pytest.raises(ValueError, match=r'Numeric|quoted amount'):
        decision.validate_metadata(metadata)
    assert decision.requested_count == 2 and decision.count_mode == 'specified'
    assert not decision.semantic_confirmed


def test_count_policy_requires_current_evidence_and_cannot_conflict_with_a_fixed_count() -> None:
    decision = _decision('数量不限。')
    with pytest.raises(ValueError, match=r'evidence.count_mode'):
        decision.validate_metadata({'intent': 'recommend', 'updates': {}, 'evidence': {},
                                    'count_mode': 'unlimited'})
    metadata = _metadata({'requested_count': 2})
    metadata['count_mode'] = 'unlimited'
    with pytest.raises(ValueError, match=r'count_mode|conflict'):
        decision.validate_metadata(metadata)
    assert decision.requested_count == 2 and decision.count_mode == 'specified'


@pytest.mark.parametrize(("message", "expected"), [
    ("想给每天写文档、做表格的工位添两样东西，帮我挑挑", 2),
    ("帮我挑三件日用品", 3),
    ("推荐三件，然后不固定数量了", None),
    ("给我两个推荐理由", None),
    ("选库存还有三件的商品", None),
    ("推荐两款，预算不限", 2),
    ("先推荐三款，再给我两款", None),
])
def test_first_fresh_recommendation_keeps_unambiguous_current_count_when_omitted(
    message: str, expected: int | None,
) -> None:
    decision = DialogueDecision(message, 'shopping', SessionReferences(), shopping_v2=True,
                                decision_version=2)
    decision.activate_semantic_authority()
    decision.validate_metadata({
        **_metadata(), 'decision_version': 2, 'revision_mode': None,
        'revision_reference': None, 'revision_target': None,
    })
    assert decision.requested_count == expected
    assert decision.count_mode == ('default' if expected is None else 'specified')
    assert decision.count_change_declared is (expected is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize(('mode', 'new_mode', 'count', 'wanted_steps'), [
    ('specified', None, 2, 2),
    ('unlimited', None, 2, 2),
    ('specified', 'unlimited', 2, 2),
    ('specified', 'default', 3, 3),
])
async def test_verified_quantity_policy_survives_budget_changes_and_reference_projection(
    mode: str, new_mode: str | None, count: int, wanted_steps: int,
) -> None:
    refs = _refs(mode, 2 if mode == 'specified' else None)
    message = '预算200元以内，继续按已有条件推荐。'
    if new_mode == 'unlimited':
        message = '预算200元以内，数量不限。'
    elif new_mode == 'default':
        message = '预算200元以内，恢复默认数量。'
    proposed = _search_call().request.model_dump(mode='json')
    if new_mode is not None:
        proposed['arguments']['dialogue']['count_mode'] = new_mode
    responses: list[ModelResponse] = [
        ModelToolCall(request=ToolCallRequest.model_validate(proposed)), _answer((0, 1)),
        _answer((0, 1, 2)),
    ]
    provider = ScriptedModelProvider(responses)
    search = Search('search_products_filtered', output=copy.deepcopy(OUTPUT))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32768)
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(2, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=message, task_mode='shopping',
                             references=refs, tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == 'verified' and len(task.recommendations) == count, task.issues
    assert result.model_steps == wanted_steps and len(search.calls) == 1
    expected_mode = new_mode or mode
    assert task.recommendation_count_mode == expected_mode
    assert task.requested_recommendation_count == (2 if expected_mode == 'specified' else None)
    projected = project_references(refs, result.presentation)
    assert projected.recommendation_count_mode == expected_mode
    assert projected.requested_recommendation_count == task.requested_recommendation_count
    assert 'requested_count' not in (projected.selected_constraints or {})
    assert all('requested_count' not in arguments and 'count_mode' not in arguments
               for _, arguments in search.calls)
