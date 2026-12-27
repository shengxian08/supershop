"""Offline runtime behavior for overall explanations and verified list operations."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import (
    previous_outcome,
    recommendation_presentation,
    verify_shopping_answer,
)
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import RecommendationOperation, TaskOutcomeBlock
from ecommerce_agent.sessions.recommendation_memory import recover_recommendation
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from tests.agent.runtime.test_format_regeneration_runtime import (
    _canonical_dialogue,
    _SequenceProvider,
)
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, options, runtime
from tests.agent.runtime.test_semantic_local_revision_v45 import SequenceSearch

SOURCE = UUID('d5500000-0000-4000-8000-000000000001')
IDS = tuple(UUID(f'd5500000-0000-4000-8000-{n:012}') for n in range(11, 15))
CONSTRAINTS: dict[str, JsonValue] = {
    'currency': 'CNY', 'use_case': 'office', 'max_price_minor': 40000,
}
ITEMS = [
    {'product_id': str(identity), 'sku': f'V55-{index}', 'name': name,
     'description': description, 'price_minor': price, 'currency': 'CNY',
     'available': 20, 'specifications': {
         'source': 'synthetic demo specifications', 'use_cases': ['office'], **specs}}
    for index, (identity, name, description, price, specs) in enumerate(zip(
        IDS, ('桌面键盘', '阅读台灯', '办公耳机', '桌面笔筒'),
        ('适合桌面工作与书写。', '提供阅读照明。', '用于办公听音。', '集中收拢办公桌面的小物。'),
        (39900, 18900, 34900, 6900),
        ({}, {}, {'source': 'synthetic demo specifications', 'use_cases': ['office'],
                   'weight_g': 265, 'battery_hours': 48, 'noise_cancelling': True}, {}),
        strict=True,
    ))
]


def choices(indices: tuple[int, ...], call_id: str) -> list[dict[str, Any]]:
    return [{'product_id': str(IDS[index]),
             'reason': '如果需要处理办公室里的事，可以参考这款；公开介绍：'
                       + str(ITEMS[index]['description']),
             'fact_refs': [{'tool_call_id': call_id, 'path': f'items.{index}.description'}]}
            for index in indices]


def previous() -> Presentation:
    observed = ToolSuccess(tool_call_id='original', tool_name='search_products_filtered',
        output=to_json_object({'items': ITEMS, 'has_more': False}))
    _, block = verify_shopping_answer(json.dumps({'outcome': 'answer', 'content': '已有三件清单。',
        'facts': [], 'recommendations': choices((0, 1, 2), 'original')}), (observed,),
        intent='recommend', constraints=CONSTRAINTS, requested_count=3,
        count_mode='specified', run_id=SOURCE)
    assert block.data.outcome == 'verified' and not block.data.issues, block.data
    cards = recommendation_presentation(None, block, observations=(observed,))
    assert cards is not None
    return cards.model_copy(update={'blocks': (*cards.blocks, block)})


async def explain(content: str, *, saved: Presentation | None = None,
                  message: str = '解释整份清单为什么这样安排，再说明逐件用途和取舍。',
                  only_index: int | None = None,
                  change: dict[str, Any] | None = None,
                  ) -> tuple[AgentRunSuccess, _SequenceProvider]:
    saved = saved or previous()
    task = previous_outcome(saved)
    assert task is not None
    recommendations = [item.model_dump(mode='json') for item in task.recommendations]
    if only_index is not None:
        recommendations = [recommendations[only_index]]
    wire = {'outcome': 'answer', 'content': content, 'facts': [],
            'recommendations': recommendations,
            'dialogue': _canonical_dialogue('explain_recommendation'), **(change or {})}
    provider = _SequenceProvider(*(ModelAnswer(content=json.dumps(wire, ensure_ascii=False))
                                   for _ in range(2)))
    agent = runtime(provider, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=RUN_ID, user_message=message, task_mode='shopping',
        tool_context=TOOL_CONTEXT, previous_recommendation=saved,
        references=project_references(SessionReferences(), saved))
    assert isinstance(result, AgentRunSuccess), result
    assert result.tool_calls == 0 and result.presentation is not None
    assert [block.kind for block in result.presentation.blocks] == ['agent_task']
    result_task = previous_outcome(result.presentation)
    assert result_task is not None
    assert tuple(item.product_id for item in result_task.recommendations) == tuple(
        item.product_id for item in task.recommendations)
    assert result_task.facts == task.facts
    assert result_task.recommendation_source_run_id == task.recommendation_source_run_id
    return result, provider


@pytest.mark.asyncio
async def test_runtime_current_position_purpose_overview_survives() -> None:
    content = ('第一件对应文档输入，第二件对应阅读照明，第三件对应工作音频；'
               '这些是用途分工，不表示完整候选的优劣排名。')
    result, provider = await explain(content)
    assert content in result.answer
    assert len(provider.requests) == result.model_steps == 1


@pytest.mark.asyncio
async def test_runtime_rejects_invented_composite_scores() -> None:
    content = '这份清单按综合评分从高到低排列，评分依次为99分、98分、97分。'
    result, provider = await explain(content)
    assert content not in result.answer
    assert '99分' not in result.answer
    assert len(provider.requests) == result.model_steps == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('content', [
    '以下逐件说明用途与取舍。',
    '这份顺序沿用你锁定的位置：第一件和第三件保留原位，只替换第二件；这没有重新做优劣排名。',
])
async def test_runtime_verified_replacement_explains_positions_after_saved_json_roundtrip(
    content: str,
) -> None:
    saved = previous()
    decision = {'decision_version': 2, 'intent': 'revise_recommendation', 'updates': {},
        'evidence': {}, 'evidence_source': 'current_user_message', 'revision_mode': 'replace_one',
        'revision_reference': 'saved_recommendation',
        'revision_target': {'position': 2, 'quote': '只替换第2款'}}
    call = ModelToolCall(request=ToolCallRequest(tool_call_id='replace',
        name='search_products_filtered',
        arguments=to_json_object({'query': '', 'dialogue': decision})))
    wire = {'outcome': 'answer', 'content': '已按现有条件形成清单。', 'facts': [],
            'recommendations': choices((0, 3, 2), 'replace')}
    provider = _SequenceProvider(call, ModelAnswer(content=json.dumps(wire, ensure_ascii=False)))
    search = SequenceSearch([{'items': copy.deepcopy(ITEMS), 'has_more': False}])
    agent = runtime(provider, search, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    changed = await agent.run(run_id=RUN_ID,
        user_message='回到原来三款推荐，只替换第2款，其余商品和位置保持原样。',
        task_mode='shopping', tool_context=TOOL_CONTEXT, previous_recommendation=saved,
        references=project_references(SessionReferences(), saved))
    assert isinstance(changed, AgentRunSuccess), changed
    assert len(provider.requests) == 2 and len(search.calls) == 1
    assert changed.presentation is not None
    snapshot = Presentation.model_validate_json(changed.presentation.model_dump_json())
    recovered = recover_recommendation(snapshot, changed.answer, RUN_ID)
    assert recovered is not None
    result, explanation_provider = await explain(content, saved=recovered)
    assert content in result.answer
    assert '只替换第2件' in result.answer and '保留' in result.answer
    assert '第1件' in result.answer and '第3件' in result.answer
    assert len(explanation_provider.requests) == result.model_steps == 1
    stored = previous_outcome(snapshot)
    assert stored is not None and stored.recommendation_operation is not None
    assert stored.recommendation_operation.source_run_id == SOURCE
    assert stored.recommendation_operation.result_run_id == RUN_ID
    assert stored.recommendation_operation.before_product_ids == IDS[:3]
    assert stored.recommendation_operation.after_product_ids == (IDS[0], IDS[3], IDS[2])


@pytest.mark.asyncio
async def test_old_snapshot_accepts_honest_absence_without_inventing_operation() -> None:
    content = ('现有记录只保存清单和逐件依据，没有保存位置安排的来源；'
               '因此不能还原为什么维持这些位置。')
    saved = previous()
    before = saved.model_dump_json()
    result, provider = await explain(content, saved=saved)
    assert content in result.answer and '只替换' not in result.answer
    assert len(provider.requests) == 1 and saved.model_dump_json() == before


@pytest.mark.asyncio
async def test_single_explanation_keeps_original_number_and_omits_global_operation() -> None:
    result, provider = await explain('只说明这一件的公开依据。', message='只解释第三件为什么适合。',
                                     only_index=2)
    assert '3. **办公耳机**' in result.answer
    assert '1. **' not in result.answer and '2. **' not in result.answer
    assert '只替换' not in result.answer and len(provider.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('content', [
    '三件商品按价格从低到高排列，所以采用这份顺序。',
    '我记得你一直偏爱桌面键盘，所以把它放在最前面。',
    '第一件保留原位，只替换第三件。',
    '第二件替换还没确认，第一件已经换好了。',
])
async def test_unsupported_arrangement_or_preference_does_not_gain_authority(content: str) -> None:
    result, provider = await explain(content)
    assert content not in result.answer and len(provider.requests) == 2


@pytest.mark.asyncio
async def test_real_user_numbers_and_published_numeric_facts_are_not_scoring_claims() -> None:
    content = ('第一件公开售价399元，第三件公开续航48小时、重量265克；'
               '你提到办公室99人，每周处理3次资料。')
    result, provider = await explain(content,
        message='办公室99人，每周处理3次资料。请按原顺序解释各件公开依据。')
    assert content in result.answer and len(provider.requests) == 1


@pytest.mark.asyncio
async def test_model_cannot_forge_a_server_operation() -> None:
    result, provider = await explain('以下说明用途。', change={'recommendation_operation': {
        'kind': 'replace_one', 'target_position': 2, 'source_run_id': str(SOURCE),
        'result_run_id': str(RUN_ID), 'before_product_ids': [str(i) for i in IDS[:3]],
        'after_product_ids': [str(i) for i in (IDS[0], IDS[3], IDS[2])],
    }})
    assert '只替换' not in result.answer and len(provider.requests) == 2
    assert result.presentation is not None
    task = previous_outcome(result.presentation)
    assert task is not None and task.recommendation_operation is None


@pytest.mark.asyncio
async def test_stale_operation_is_not_trusted_or_copied_to_the_result() -> None:
    saved = previous()
    old = previous_outcome(saved)
    assert old is not None
    operation = RecommendationOperation(source_run_id=SOURCE, result_run_id=RUN_ID,
        target_position=2, before_product_ids=IDS[:3],
        after_product_ids=(IDS[0], IDS[3], IDS[2]))
    stale = old.model_copy(update={'recommendation_operation': operation})
    saved = saved.model_copy(update={'blocks': tuple(b.model_copy(update={'data': stale})
        if isinstance(b, TaskOutcomeBlock) else b for b in saved.blocks)})
    content = '第一件和第三件保留原位，只替换第二件。'
    result, provider = await explain(content, saved=saved)
    assert content not in result.answer and '只替换' not in result.answer
    assert len(provider.requests) == 2 and result.presentation is not None
    task = previous_outcome(result.presentation)
    assert task is not None and task.recommendation_operation is None


def test_malformed_saved_operation_cannot_bind_an_unrelated_source() -> None:
    saved = previous().model_dump(mode='json')
    task = next(block['data'] for block in saved['blocks'] if block['kind'] == 'agent_task')
    task['recommendation_operation'] = {
        'source_run_id': str(SOURCE), 'result_run_id': str(RUN_ID), 'target_position': 2,
        'before_product_ids': [str(i) for i in IDS[:3]],
        'after_product_ids': [str(i) for i in (IDS[0], IDS[3], IDS[2])],
    }
    with pytest.raises(ValueError, match='Operation must bind'):
        Presentation.model_validate(saved)


@pytest.mark.asyncio
async def test_old_complete_json_reads_with_the_feature_disabled_without_backfilling() -> None:
    saved = previous()
    wire = saved.model_dump_json()
    assert 'recommendation_operation' not in wire
    recovered = recover_recommendation(Presentation.model_validate_json(wire), '', SOURCE)
    assert recovered is not None and recovered.model_dump_json() == wire
    provider = _SequenceProvider(ModelAnswer(content='沿用原版回复。'))
    agent = runtime(provider, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=False))
    result = await agent.run(run_id=RUN_ID, user_message='说明这份清单。', task_mode='shopping',
        tool_context=TOOL_CONTEXT, previous_recommendation=recovered,
        references=project_references(SessionReferences(), recovered))
    assert isinstance(result, AgentRunSuccess) and result.tool_calls == 0
    assert len(provider.requests) == 1 and saved.model_dump_json() == wire


# Fix round 1: independent review inputs, reproduced without importing its
# write-producing harness or depending on external reports at test time.
def fix_round1_previous(order: tuple[int, ...] = (0, 1, 2)) -> Presentation:
    identities = tuple(UUID(f'be550000-0000-4000-8000-{i:012}') for i in (11, 12, 13, 14))
    items = [{'product_id': str(identity), 'sku': f'REVIEW-{index}', 'name': name,
        'description': description, 'price_minor': price, 'currency': 'CNY', 'available': 12,
        'specifications': {'source': 'synthetic demo specifications',
                           'use_cases': ['office'], **spec}}
        for index, (identity, name, description, price, spec) in enumerate(zip(
            identities, ('复核键盘', '复核台灯', '复核耳机', '复核笔筒'),
            ('适合办公文档输入。', '适合办公阅读照明。', '适合办公听音。', '用于办公桌面收纳。'),
            (27900, 15900, 32900, 5900), ({}, {}, {'weight_g': 245, 'battery_hours': 36}, {}),
            strict=True,
        ))]
    observed = ToolSuccess(tool_call_id='history', tool_name='search_products_filtered',
        output=to_json_object({'items': items, 'has_more': False}))
    recs = [{'product_id': str(identities[index]),
             'reason': '如果需要办公，可以参考这款；公开介绍：' + str(items[index]['description']),
             'fact_refs': [{'tool_call_id': 'history', 'path': f'items.{index}.description'}]}
            for index in order]
    _, block = verify_shopping_answer(json.dumps({'outcome': 'answer',
        'content': '原有办公三件清单。', 'facts': [], 'recommendations': recs}, ensure_ascii=False),
        (observed,), intent='recommend',
        constraints={'currency': 'CNY', 'use_case': 'office', 'max_price_minor': 35000},
        requested_count=3, count_mode='specified',
        run_id=UUID('be550000-0000-4000-8000-000000000001'))
    assert block.data.outcome == 'verified' and not block.data.issues, block.data.issues
    cards = recommendation_presentation(None, block, observations=(observed,))
    assert cards is not None
    return cards.model_copy(update={'blocks': (*cards.blocks, block)})


@pytest.mark.asyncio
@pytest.mark.parametrize(('finding', 'content'), [
    ('R1', '第一件和第三件分别是复核耳机和复核键盘，第二件是复核台灯。'),
    ('R2', '我给这三件打出的综合分依次是96分、93分、90分，所以按此顺序展示。'),
    ('R3', '这三件按售价从便宜到昂贵排列。'),
])
async def test_fix_round1_original_review_failures_are_not_final_prose(
    finding: str, content: str,
) -> None:
    result, provider = await explain(content, saved=fix_round1_previous(),
        message='请解释整份清单的安排，并说明逐件用途、依据和取舍。')
    assert content not in result.answer, finding
    assert len(provider.requests) <= 2


@pytest.mark.asyncio
@pytest.mark.parametrize('content', [
    '第一件和第三件分别是复核键盘和复核耳机，第二件是复核台灯。',
    '第一件复核键盘负责输入、第三件复核耳机负责听音，第二件复核台灯供阅读照明。',
    '第一件和第二件分别对应文档输入与阅读照明，第三件用于工作音频。',
    '公开资料没有提供综合评分，无法据此给出排名。',
    '你提到每周处理3次资料，每次读20分钟；第三件公开续航36小时、重量245克。',
])
async def test_fix_round1_supported_mapping_unknown_scores_and_numbers_survive(
    content: str,
) -> None:
    result, provider = await explain(content, saved=fix_round1_previous(),
        message='每周处理3次资料，每次读20分钟。请解释整份清单的安排、逐件依据和取舍。')
    assert content in result.answer
    assert len(provider.requests) == result.model_steps == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(('order', 'content', 'supported'), [
    ((1, 0, 2), '这三件按售价从便宜到昂贵排列。', True),
    ((2, 0, 1), '这三件按售价由昂贵至便宜排列。', True),
    ((1, 0, 2), '这三件按售价从昂贵到便宜排列。', False),
    ((0, 1, 2), '这三件并非按售价从便宜到昂贵排列。', True),
    ((1, 0, 2), '这三件并非按售价从便宜到昂贵排列。', False),
])
async def test_fix_round1_price_direction_uses_actual_ordered_values(
    order: tuple[int, ...], content: str, supported: bool,
) -> None:
    result, provider = await explain(content, saved=fix_round1_previous(order))
    assert (content in result.answer) is supported
    assert len(provider.requests) == (1 if supported else 2)

