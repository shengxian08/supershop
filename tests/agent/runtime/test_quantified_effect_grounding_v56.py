"""Previously executed complete PUBLIC4; controlled repetition is not a second real answer."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.agent.models.comparisons import ComparisonExplanation
from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.quantified_effects import unsupported_effects
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.presentation.models import Presentation, ProductComparisonBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_recorded_explanations_v56 import FIXTURE as EXPLANATIONS
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, options, runtime

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v56_public4_quantified_effect.json')
                    .read_text(encoding='utf-8'))
PUBLIC = next(e['content'] for e in FIXTURE['original_visible_model_events']
              if e['kind'] == 'answer')
WIRE = json.loads(PUBLIC)


async def recorded_comparison(*, wire: dict[str, Any] | None = None,
                              rows: list[dict[str, Any]] | None = None,
                              ) -> tuple[AgentRunSuccess, _SequenceProvider]:
    events = FIXTURE['original_visible_model_events']
    call = next(e['request'] for e in events if e['kind'] == 'tool')
    content = PUBLIC if wire is None else json.dumps(wire, ensure_ascii=False)
    # There was one real PUBLIC answer. A controlled identical repeat tests the
    # existing single-correction exhaustion path without inventing a provider event.
    provider = _SequenceProvider(ModelToolCall(request=ToolCallRequest.model_validate(call)),
        ModelAnswer(content=content), ModelAnswer(content=content))
    output = copy.deepcopy(FIXTURE['reconstructed_observations'][0]['output'])
    if rows is not None:
        output['items'] = rows
    tool = StubTool('compare_products', output=output)
    saved = Presentation.model_validate(EXPLANATIONS['source2'])
    agent = runtime(provider, tool, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2,
        max_answer_bytes=32768, run_timeout_seconds=10, model_timeout_seconds=2))
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(2, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=FIXTURE['message'], task_mode='shopping',
        tool_context=TOOL_CONTEXT, previous_recommendation=saved,
        references=project_references(SessionReferences(), saved))
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None and result.tool_calls == len(tool.calls) == 1
    return result, provider


@pytest.mark.asyncio
async def test_complete_public4_does_not_publish_or_persist_unproved_cable_reduction() -> None:
    result, provider = await recorded_comparison()
    assert result.presentation is not None
    assert '少一根线' not in result.answer
    assert '少一根线' not in result.presentation.model_dump_json()
    assert '顺手补电' in result.answer
    assert WIRE['comparison']['groups'][0]['items'][1]['reason'] in result.answer
    for text in ('1. **无线充电支架**', '2. **桌面机械键盘**', '260', '尚未提供'):
        assert text in result.answer
    cards = [p for b in result.presentation.blocks if isinstance(b, ProductComparisonBlock)
             for p in b.data.items]
    assert [p.price_minor for p in cards] == [13900, 39900]
    assert len(provider.requests) == result.model_steps == 3  # tool + original + controlled repeat
    task = previous_outcome(result.presentation)
    assert task is not None and task.comparison_details is not None and task.issues
    original = ComparisonExplanation.model_validate(WIRE['comparison']).groups[0].model_dump(
        mode='json')
    checked = task.comparison_details.groups[0].model_dump(mode='json')
    assert checked['items'][0]['reason'] == original['items'][0]['reason'].replace('、少一根线', '')
    assert checked['items'][1] == original['items'][1]
    for first, second in zip(checked['items'], original['items'], strict=True):
        assert first['product_id'] == second['product_id']
        assert first['fact_refs'] == second['fact_refs']
    assert checked['differences'] == original['differences']
    assert checked['unknowns'] == original['unknowns']
    persisted = Presentation.model_validate_json(result.presentation.model_dump_json())
    assert persisted == result.presentation


@pytest.mark.parametrize(('claim', 'description', 'unsupported'), [
    ('这款少一根线。', '为桌面留出清爽空间。', True),
    ('这款可减少2条充电线。', '为桌面留出清爽空间。', True),
    ('这款可节省三个接口。', '为桌面留出清爽空间。', True),
    ('这款会多一根线。', '为桌面留出清爽空间。', True),
    ('这款不会减少一根线。', '为桌面留出清爽空间。', True),
    ('这款减少-1根线。', '为桌面留出清爽空间。', True),
    ('这款少一根线。', '公开介绍：可减少一根线。', False),
    ('这款少两条充电线。', '公开介绍：可减少2条充电线。', False),
    ('这款不会减少一根线。', '本品不会减少一根线。', False),
    ('这款少一根线。', '本品不会减少一根线。', True),
    ('这款不会减少一根线。', '本品可以减少一根线。', True),
    ('这款少两根线。', '本品减少一根线。', True),
    ('这款少一根线。', '配有一根线。', True),
    ('这款少一根线。', '本品减少一次操作。', True),
    ('这款少一根线。', '不能保证减少一根线。', True),
    ('若你希望少一根线，可以先核对资料。', '为桌面留出清爽空间。', False),
    ('你要求少一根线。', '为桌面留出清爽空间。', False),
    ('这款满足你希望少一根线的需求。', '为桌面留出清爽空间。', True),
    ('目前不能保证少一根线。', '为桌面留出清爽空间。', False),
])
def test_quantified_effects_require_same_product_quantity_direction_and_state(
    claim: str, description: str, unsupported: bool,
) -> None:
    assert bool(unsupported_effects(claim, {'name': '无线充电支架',
                                          'description': description})) is unsupported


def test_quantity_in_public_name_or_another_product_is_not_effect_evidence() -> None:
    subject = {'name': '少一根线无线充电支架', 'description': '为桌面留出清爽空间。'}
    assert not unsupported_effects(subject['name'], subject)  # exact identity only
    assert unsupported_effects('这款少一根线。', subject)


@pytest.mark.asyncio
async def test_explicit_same_product_effect_preserves_original_reason_without_repair() -> None:
    wire = copy.deepcopy(WIRE)
    rows = copy.deepcopy(FIXTURE['reconstructed_observations'][0]['output']['items'])
    rows[0]['description'] += '本品可减少一根线。'
    for fact in wire['facts']:
        if fact['path'] == 'items.0.description':
            fact['value'] = rows[0]['description']
    result, provider = await recorded_comparison(wire=wire, rows=rows)
    assert WIRE['comparison']['groups'][0]['items'][0]['reason'] in result.answer
    assert len(provider.requests) == 2
    task = previous_outcome(result.presentation)
    assert task is not None and not task.issues and task.answer_origin == 'grounded'


@pytest.mark.asyncio
async def test_another_products_public_quantity_does_not_prove_the_first_products_effect() -> None:
    wire = copy.deepcopy(WIRE)
    rows = copy.deepcopy(FIXTURE['reconstructed_observations'][0]['output']['items'])
    rows[1]['description'] += '本品可减少一根线。'
    for fact in wire['facts']:
        if fact['path'] == 'items.1.description':
            fact['value'] = rows[1]['description']
    result, provider = await recorded_comparison(wire=wire, rows=rows)
    assert '少一根线' not in result.answer
    assert len(provider.requests) == 3


@pytest.mark.parametrize(('claim', 'unsupported'), [
    ('不是不能少一根线。', True),
    ('不能少一根线。', False),
])
def test_double_negation_does_not_borrow_a_single_negative_public_effect(
    claim: str, unsupported: bool,
) -> None:
    assert bool(unsupported_effects(claim, {'description': '不能少一根线。'})) is unsupported
