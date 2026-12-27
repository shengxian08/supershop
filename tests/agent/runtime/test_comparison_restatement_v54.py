"""Repeated references remain the same checked comparison participants."""
# ruff: noqa: RUF001
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.presentation.models import (
    Presentation,
    ProductComparisonBlock,
    ProductSearchBlock,
)
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, options, runtime

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v54_public_first_four_regressions.json')
                    .read_text(encoding='utf-8'))
PREVIOUS = Presentation.model_validate(FIXTURE['comparison']['previous_presentation'])
SAVED = previous_outcome(PREVIOUS)
assert SAVED is not None
REFERENCES = project_references(SessionReferences(), PREVIOUS)
IDENTITIES = REFERENCES.candidate_product_ids


def prepare(message: str, *, references: SessionReferences = REFERENCES,
            request: ToolCallRequest | None = None) -> ToolCallRequest:
    decision = InteractionDecision(message, 'shopping', references, read_product_ordinals=True)
    decision.confirm_read_intent('compare')
    request = request or ToolCallRequest(tool_call_id='controlled-v54-comparison',
        name='compare_products', arguments=to_json_object({'product_ids': [str(IDENTITIES[0]),
                                                                        str(IDENTITIES[1])]}))
    return decision.prepare(request)


def test_actual_fourth_message_preserves_the_two_correct_requested_identities_and_order() -> None:
    request = ToolCallRequest.model_validate(FIXTURE['comparison']['requests'][0])
    prepared = prepare(FIXTURE['comparison']['message'], request=request)
    assert prepared.arguments['product_ids'] == request.arguments['product_ids'] == (
        str(IDENTITIES[2]), str(IDENTITIES[0]))


@pytest.mark.parametrize(('message', 'positions'), [
    ('比较第3件和第1件。', (3, 1)),
    ('比较第3件和第1件，顺序为第3件、第1件。', (3, 1)),
    ('比较第3件、第2件和第1件，依次为第3件、第2件、第1件。', (3, 2, 1)),
    ('比较第4件、第2件、第3件和第1件，依次为第4件、第2件、第3件、第1件。', (4, 2, 3, 1)),
    ('比较第1件和第3件，先放原第3件，再放原第1件。', (3, 1)),
    ('比较第3件和第1件，先说价格，再说现货。', (3, 1)),
])
def test_two_to_four_participants_and_explicit_order_are_not_occurrence_counts(
    message: str, positions: tuple[int, ...],
) -> None:
    ids = (*IDENTITIES, UUID('00000000-0000-0000-0000-000000000054'))
    refs = REFERENCES.model_copy(update={'candidate_product_ids': ids})
    result = prepare(message, references=refs)
    assert result.arguments['product_ids'] == tuple(str(ids[index-1]) for index in positions)


@pytest.mark.parametrize(('message', 'changes'), [
    ('比较第1件和第1件。', {}),
    ('比较第4件和第1件。', {}),
    ('比较第3件和第1件，先放第3件，再放第1件。', {'candidates_truncated': True}),
    ('比较原推荐第3件和当前清单第1件。', {}),
    ('比较中间那件和第1件。', {'candidate_product_ids': IDENTITIES[:2]}),
    ('比较最后两件和第1件。', {}),
    ('比较第1件和第3件，先放第1件，再放第3件；先放第3件，再放第1件。', {}),
])
def test_self_comparison_or_unbound_ambiguous_sources_remain_rejected(
    message: str, changes: dict[str, Any],
) -> None:
    refs = REFERENCES.model_copy(update=changes)
    with pytest.raises(ValueError):
        prepare(message, references=refs)


@pytest.mark.asyncio
@pytest.mark.parametrize('message', [FIXTURE['comparison']['message'], '比较第3件和第1件。'])
async def test_actual_comparison_request_reads_once_and_renders_only_the_requested_order(
    message: str,
) -> None:
    # The actual fourth turn never acquired these facts. This controlled output
    # reconstructs the two public third-turn rows and proves the repaired path.
    assert SAVED is not None
    originals = {item.product_id: item for block in PREVIOUS.blocks
                 if isinstance(block, ProductSearchBlock) for item in block.data.items}
    rows = []
    for identity in (IDENTITIES[2], IDENTITIES[0]):
        row = originals[identity].model_dump(mode='json')
        row['description'] = next(fact.value for fact in SAVED.facts
            if fact.product_id == identity and fact.path.endswith('.description'))
        rows.append(row)
    request = ToolCallRequest.model_validate(FIXTURE['comparison']['requests'][0])
    reasons = ('若你要把书桌零碎物收拢，公开介绍为装下随身小物的帆布包。',
               '若你在书桌看资料，公开介绍为柔和光线陪伴阅读。')
    answer = {'outcome': 'answer', 'content': '比较说明',
        'facts': [{'tool_call_id': request.tool_call_id, 'path': f'items.{index}.{field}',
                   'value': row[field]} for index, row in enumerate(rows)
                  for field in ('name', 'description', 'price_minor', 'currency', 'available')],
        'comparison': {'groups': [{'tool_call_id': request.tool_call_id,
            'items': [{'product_id': row['product_id'], 'reason': reason,
                'fact_refs': [{'tool_call_id': request.tool_call_id,
                               'path': f'items.{index}.description'}]}
                for index, (row, reason) in enumerate(zip(rows, reasons, strict=True))]}]}}
    final = ModelAnswer(content=json.dumps(answer, ensure_ascii=False))
    provider = _SequenceProvider(ModelToolCall(request=request), final, final)
    output: Any = {'items': rows, 'has_more': False, 'observed_at': rows[0]['observed_at']}
    compare = StubTool('compare_products', output=output)
    write = StubTool('propose_cart_change')
    before = PREVIOUS.model_dump_json()
    agent = runtime(provider, compare, write, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=RUN_ID, user_message=message,
        task_mode='shopping', references=REFERENCES, previous_recommendation=PREVIOUS,
        tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.outcome == 'verified', task.issues
    assert len(provider.requests) == 2 and len(compare.calls) == 1 and not write.calls
    assert compare.calls[0][1]['product_ids'] == (str(IDENTITIES[2]), str(IDENTITIES[0]))
    assert tuple(item.product_id for block in result.presentation.blocks
        if isinstance(block, ProductComparisonBlock) for item in block.data.items) == (
            IDENTITIES[2], IDENTITIES[0])
    assert task.constraints == SAVED.constraints
    assert PREVIOUS.model_dump_json() == before


@pytest.mark.parametrize('message', [
    '比较第1件和第3件，先列出原第3件，再列出原第1件。',
    '比较第1件和第3件，先列原第3件，再列原第1件。',
    '比较第1件和第3件，先把原第3件列出来，再把原第1件列出来。',
    '比较第1件和第3件，首先说明原第3件，然后说明原第1件。',
    '比较第1件和第3件，原第3件先列出来，原第1件再列出来。',
])
def test_fix_round1_natural_explicit_order_does_not_overwrite_correct_model_order(
    message: str,
) -> None:
    correct = ToolCallRequest.model_validate(FIXTURE['comparison']['requests'][0])
    result = prepare(message, request=correct)
    assert result.arguments['product_ids'] == correct.arguments['product_ids'] == (
        str(IDENTITIES[2]), str(IDENTITIES[0]))


def test_fix_round1_unrecognized_conflicting_restatement_cannot_silently_reorder() -> None:
    message = '比较第1件和第3件，甲段第3件乙段第1件。'
    correct = ToolCallRequest.model_validate(FIXTURE['comparison']['requests'][0])
    with pytest.raises(ValueError):
        prepare(message, request=correct)
