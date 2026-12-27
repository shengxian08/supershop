"""Known regressions: complete first PUBLIC answers, with a checked replacement chain."""
# ruff: noqa: RUF001
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ModelAnswer,
    ModelToolCall,
    UserMessage,
)
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome
from ecommerce_agent.agent.runtime.shopping_arrangements import operation_claim_text
from ecommerce_agent.agent.runtime.subject_spans import product_alias_indices
from ecommerce_agent.agent.runtime.user_context_claims import unsupported_user_context
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.recommendation_memory import recover_recommendation
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_runtime import TOOL_CONTEXT, options, runtime
from tests.agent.runtime.test_semantic_local_revision_v45 import SequenceSearch

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v55_recorded_explanations.json')
                    .read_text(encoding='utf-8'))


async def checked_replacement() -> Presentation:
    """Replay actual tool requests/results; generate provenance through the real verifier."""
    case = FIXTURE['replacement6']
    saved = Presentation.model_validate(FIXTURE['source2'])
    provider = _SequenceProvider(*[
        ModelToolCall(request=ToolCallRequest.model_validate(request))
        for request in case['tool_requests']], ModelAnswer(content=case['first_public_content']))
    search = SequenceSearch(case['observations_reconstructed'])
    agent = runtime(provider, search, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(0.5, 65536))
    result = await agent.run(run_id=UUID(case['run_id']), user_message=case['message'],
        task_mode='shopping', tool_context=TOOL_CONTEXT, previous_recommendation=saved,
        references=project_references(SessionReferences(), saved))
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    outcome = previous_outcome(result.presentation)
    assert outcome is not None and outcome.outcome == 'verified', outcome
    assert not outcome.issues, outcome.issues
    assert outcome.verified_operation() is not None
    assert len(search.calls) == 3 and len(provider.requests) == 4
    snapshot = Presentation.model_validate_json(result.presentation.model_dump_json())
    recovered = recover_recommendation(snapshot, result.answer, UUID(case['run_id']))
    assert recovered is not None
    return recovered


async def recorded_explanation(turn: int, *, override: dict[str, Any] | None = None,
                               message: str | None = None,
                               saved: Presentation | None = None,
                               ) -> tuple[AgentRunSuccess, _SequenceProvider]:
    case = FIXTURE['cases'][str(turn)]
    saved = saved or (await checked_replacement() if turn == 7
                      else Presentation.model_validate(FIXTURE['source2']))
    content = case['first_public_content']
    if override is not None:
        content = json.dumps({**json.loads(content), **override}, ensure_ascii=False)
    # The second identical answer permits observing the existing one-repair fallback.
    # Success must use the first untouched answer; no later provider response is selected.
    provider = _SequenceProvider(ModelAnswer(content=content), ModelAnswer(content=content))
    agent = runtime(provider, runtime_options=replace(options(),
        shopping_dialogue_v2_enabled=True, shopping_decision_version=2, max_answer_bytes=32768))
    result = await agent.run(run_id=UUID('d5600000-0000-4000-8000-000000000007'),
        user_message=message or case['message'], task_mode='shopping', tool_context=TOOL_CONTEXT,
        previous_recommendation=saved, references=project_references(SessionReferences(), saved),
        history=tuple(message for user, assistant in zip(
            FIXTURE['user_history'][:turn - 1], FIXTURE['assistant_history'][:turn - 1],
            strict=True)
            for message in (UserMessage(content=user), AssistantMessage(content=assistant))))
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None and result.tool_calls == 0
    assert [block.kind for block in result.presentation.blocks] == ['agent_task']
    return result, provider


@pytest.mark.asyncio
@pytest.mark.parametrize('turn', [3, 7])
async def test_complete_first_public_explanation_survives_runtime(turn: int) -> None:
    result, provider = await recorded_explanation(turn)
    wire = json.loads(FIXTURE['cases'][str(turn)]['first_public_content'])
    assert wire['content'] in result.answer
    assert result.model_steps == len(provider.requests) == 1
    assert '没有保存可核验的局部替换操作' not in result.answer
    for index, item in enumerate(wire['recommendations'], 1):
        assert f'{index}. **' in result.answer and item['reason'] in result.answer
    task = previous_outcome(result.presentation)
    assert task is not None and not task.issues
    assert [str(item.product_id) for item in task.recommendations] == [
        item['product_id'] for item in wire['recommendations']]
    assert [item.model_dump(mode='json')['fact_refs'] for item in task.recommendations] == [
        item['fact_refs'] for item in wire['recommendations']]


@pytest.mark.asyncio
async def test_single_structured_target_keeps_original_position() -> None:
    item = json.loads(FIXTURE['cases']['3']['first_public_content'])['recommendations'][2]
    result, provider = await recorded_explanation(3, message='只解释第三件。', override={
        'content': '只说明第三件的公开依据。', 'recommendations': [item]})
    assert '3. **' in result.answer
    assert '1. **' not in result.answer and '2. **' not in result.answer
    assert len(provider.requests) == 1


@pytest.mark.parametrize(('claim', 'sources', 'unsupported'), [
    ('先按“你每天最常做哪件事”来判断。', (), False),
    ('先想清楚你每天最常做哪件事，再决定。', (), False),
    ('我记得你每天打字8小时。', (), True),
    ('按你每天打字8小时来判断。', (), True),
    ('你每天打字。', ('我每天打字。',), False),
    ('我记得你每天打字8小时，所以问你最常做哪件事。', (), True),
    ('按你每天打字8小时最常做哪件事来判断。', (), True),
])
def test_questions_are_advice_but_asserted_habits_require_user_sources(
    claim: str, sources: tuple[str, ...], unsupported: bool,
) -> None:
    assert unsupported_user_context(claim, sources) is unsupported


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['duplicate', 'unknown', 'cross_ref', 'missing'])
async def test_invalid_targets_repair_once_then_replay_whole_bound_source(change: str) -> None:
    wire = json.loads(FIXTURE['cases']['3']['first_public_content'])
    items = wire['recommendations']
    if change == 'duplicate':
        items[1] = items[0]
    elif change == 'unknown':
        items[1]['product_id'] = 'd5600000-0000-4000-8000-000000000999'
    elif change == 'cross_ref':
        items[1]['fact_refs'] = items[0]['fact_refs']
    else:
        items.pop()
    result, provider = await recorded_explanation(3,
        message='请解释完整清单以及为什么第二件会在这里。', override={
            'content': '以下解释整份清单。', 'recommendations': items})
    assert len(provider.requests) == 2
    assert all(f'{index}. **' in result.answer for index in (1, 2, 3))
    task = previous_outcome(result.presentation)
    assert task is not None and task.issues and task.answer_origin == 'fallback'


@pytest.mark.asyncio
@pytest.mark.parametrize(('content', 'supported'), [
    ('第二件是本次唯一换入的方向。', True),
    ('第三件是本次唯一换入的方向。', False),
    ('第二件是全店唯一符合办公用途的商品。', False),
    ('第二件由阅读照明方向转为收纳方向。', True),
    ('第一件由阅读照明方向转为收纳方向。', False),
    ('第二件由收纳方向转为阅读照明方向。', False),
    ('整份分工从“打字、阅读、补电”变成“打字、收纳、补电”。', True),
    ('整份分工从“阅读、打字、补电”变成“打字、收纳、补电”。', False),
    ('第一件公开售价399元。', True),
    ('第一件公开售价99元。', False),
    ('第一件续航99小时。', False),
    ('整份清单评分99分。', False),
])
async def test_current_and_temporal_claims_use_their_own_evidence(
    content: str, supported: bool,
) -> None:
    result, provider = await recorded_explanation(7, override={'content': content})
    assert (content in result.answer) is supported
    assert len(provider.requests) == (1 if supported else 2)
    assert all(f'{index}. **' in result.answer for index in (1, 2, 3))


@pytest.mark.asyncio
async def test_old_v55_snapshot_is_not_backfilled_with_removed_facts() -> None:
    saved = Presentation.model_validate(FIXTURE['cases']['7']['original_result']['presentation'])
    before = saved.model_dump_json()
    task = previous_outcome(saved)
    assert task is not None
    operation = task.verified_operation()
    assert operation is not None and operation.removed_evidence is None
    result, provider = await recorded_explanation(7, saved=saved)
    assert len(provider.requests) == 2
    assert json.loads(FIXTURE['cases']['7']['first_public_content'])['content'] not in result.answer
    assert '缺少被替换商品当时的公开资料' in result.answer
    assert all(f'{index}. **' in result.answer for index in (1, 2, 3))
    assert saved.model_dump_json() == before


@pytest.mark.asyncio
async def test_removed_evidence_is_server_built_bound_and_revalidated_after_copy() -> None:
    saved = await checked_replacement()
    task = previous_outcome(saved)
    assert task is not None
    operation = task.verified_operation()
    assert operation is not None and operation.removed_evidence is not None
    removed = operation.removed_evidence
    assert removed.recommendation.product_id == operation.before_product_ids[1]
    source = previous_outcome(Presentation.model_validate(FIXTURE['source2']))
    assert source is not None
    assert removed.recommendation == source.recommendations[1]
    assert removed.facts == tuple(f for f in source.facts
                                 if f.product_id == source.recommendations[1].product_id)
    wrong = removed.model_copy(update={'recommendation': task.recommendations[0]})
    stale = task.model_copy(update={'recommendation_operation': operation.model_copy(
        update={'removed_evidence': wrong})})
    assert stale.verified_operation() is None
    corrupted = saved.model_copy(update={'blocks': tuple(
        b.model_copy(update={'data': stale}) if isinstance(b, TaskOutcomeBlock) else b
        for b in saved.blocks)})
    result, provider = await recorded_explanation(7, saved=corrupted)
    assert len(provider.requests) == 2
    final = previous_outcome(result.presentation)
    assert final is not None and final.recommendation_operation is None


def test_snapshot_recovery_refuses_an_unrelated_source_run() -> None:
    saved = Presentation.model_validate(FIXTURE['source2'])
    assert recover_recommendation(saved, '', UUID('d5600000-0000-4000-8000-000000000999')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(('content', 'supported'), [
    ('键盘是本次唯一换入的方向。', False),
    ('收纳包是本次唯一换入的方向。', True),
    ('桌面机械键盘是本次唯一换入的方向。', False),
    ('帆布收纳包是本次唯一换入的方向。', True),
    ('未知物品是本次唯一换入的方向。', False),
    ('本次唯一换入的方向。', False),
    ('第二件键盘是本次唯一换入的方向。', False),
    ('第二件收纳包是本次唯一换入的方向。', True),
])
async def test_fix_round1_local_unique_alias_binds_actual_changed_product(
    content: str, supported: bool,
) -> None:
    # Same exact PUBLIC7 envelope and checked source2 -> replace6 -> persisted
    # result; only content is changed. The original 3 IDs/reasons/refs remain.
    result, provider = await recorded_explanation(7, override={'content': content})
    assert (content in result.answer) is supported
    assert len(provider.requests) == (1 if supported else 2)
    task = previous_outcome(result.presentation)
    assert task is not None
    assert (task.answer_origin == 'grounded' and not task.issues) is supported
    assert all(f'{index}. **' in result.answer for index in (1, 2, 3))


@pytest.mark.asyncio
async def test_fix_round1_ambiguous_alias_cannot_project_a_local_unique_claim() -> None:
    saved = await checked_replacement()
    task = previous_outcome(saved)
    assert task is not None
    operation = task.verified_operation()
    assert operation is not None
    # Different products in the same category make the short noun ambiguous.
    names = ('旅行收纳包', '帆布收纳包', '无线充电支架')
    content = '收纳包是本次唯一换入的方向。'
    assert operation_claim_text(content, operation, names) == content
    assert '唯一' not in operation_claim_text('帆布收纳包是本次唯一换入的方向。', operation, names)


def test_fix_round2_exact_public_name_includes_its_trailing_qualifier() -> None:
    name = '帆布收纳包（合成样品）'
    assert product_alias_indices(name, (name, '旅行收纳包（通勤版）')) == {0}


def test_fix_round2_shared_short_name_keeps_all_qualified_identities() -> None:
    names = ('帆布收纳包（旅行版）', '帆布收纳包(通勤版)')
    assert product_alias_indices('收纳包', names) == {0, 1}


def test_fix_round2_unique_suffix_of_a_qualified_public_name_resolves() -> None:
    assert product_alias_indices('收纳包', ('帆布收纳包（旅行版）', '无线充电支架')) == {0}


def test_fix_round2_middle_substring_and_single_character_supply_no_identity() -> None:
    names = ('帆布收纳包（旅行版）', '无线充电支架')
    assert not product_alias_indices('收纳', names)
    assert not product_alias_indices('包', names)
