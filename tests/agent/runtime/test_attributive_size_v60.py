"""Captured public V59 draft plus DERIVED catalog tool/state; local regression, no model replay."""

# ruff: noqa: RUF001
import copy
import json
from pathlib import Path
from typing import Any, NoReturn, cast
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall, SystemMessage
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.shopping_answers import _unsupported_text
from ecommerce_agent.presentation.models import ProductSearchBlock
from ecommerce_agent.tools.contracts import ToolCallRequest
from ecommerce_agent.tools.executor import ToolExecutor
from tests.agent.runtime.test_runtime import TOOL_CONTEXT
from tests.agent.runtime.test_verified_retention_v59 import OfflineExecutor, task_of

F = json.loads((Path(__file__).parent / 'fixtures/v60_attributive_size_recorded.json').read_bytes())
ENVELOPE = json.loads(F['provider_answer'])
VASE = F['derived_tool_output']['items'][1]


@pytest.fixture(autouse=True)
def no_real_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError('V60 recorded control prohibits network/subprocess')

    # Windows asyncio uses a local socket pair to wake its loop; block HTTP transport
    # itself instead of disabling that interpreter-internal loop construction.
    monkeypatch.setattr('httpx.Client.send', blocked)
    monkeypatch.setattr('httpx.AsyncClient.send', blocked)
    monkeypatch.setattr('urllib.request.urlopen', blocked)
    monkeypatch.setattr('subprocess.Popen', blocked)


async def recorded(
    final: str, output: dict[str, Any] | None = None,
) -> tuple[Any, ScriptedModelProvider, OfflineExecutor]:
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest.model_validate(F['tool_request'])),
        ModelAnswer(content=final),
    ])
    output = F['derived_tool_output'] if output is None else output
    executor = OfflineExecutor(copy.deepcopy(output))
    runtime = AgentRuntime(
        model_provider=provider, context_builder=ContextBuilder('Use only supplied tools.'),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(6, 5, 10, 2, 20000,
            shopping_dialogue_v2_enabled=True, shopping_decision_version=2),
    )
    result = await runtime.run(
        run_id=UUID(F['run_id']), user_message=F['message'], task_mode='shopping',
        reasoning_effort='high', references=SessionReferences(selected_task='shopping'),
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess), result
    return result, provider, executor


@pytest.mark.asyncio
async def test_captured_bad_intro_uses_existing_neutral_fallback_without_touching_choices() -> None:
    safe = copy.deepcopy(ENVELOPE)
    safe['content'] = '以下两款按公开用途供你比较。'
    baseline, _, _ = await recorded(json.dumps(safe, ensure_ascii=False))
    result, provider, executor = await recorded(F['provider_answer'])
    task, good = task_of(result.presentation), task_of(baseline.presentation)
    assert task.outcome == 'verified'
    assert task.answer_origin == 'fallback', 'unsupported attributive size must not remain grounded'
    assert task.summary != ENVELOPE['content'] and '小花瓶' not in result.answer
    assert '未采用模型开场' in ''.join(task.issues)
    assert task.recommendations == good.recommendations
    assert task.facts == good.facts
    assert task.recommendation_source_run_id == good.recommendation_source_run_id
    assert task.recommendation_source_run_id == UUID(F['run_id'])
    assert task.constraints == good.constraints
    assert (task.recommendation_count_mode, task.requested_recommendation_count) == ('specified', 2)
    assert [r.reason for r in task.recommendations] == [
        v['reason'] for v in ENVELOPE['recommendations']
    ]
    assert '如果你想给沙发增添舒适靠垫，可考虑这款' in result.answer
    assert '具体填充材质尚未提供' in result.answer and '尺寸尚未提供' in result.answer
    def cards(value: Any) -> list[Any]:
        return [p for b in value.presentation.blocks
                if isinstance(b, ProductSearchBlock) for p in b.data.items]

    assert cards(result) == cards(baseline)
    assert [str(p.product_id) for p in cards(result)] == [
        v['product_id'] for v in ENVELOPE['recommendations']
    ]
    assert len(provider.requests) == result.model_steps == 2
    assert len(executor.calls) == result.tool_calls == 1
    assert all(request.reasoning_effort == 'high' for request in provider.requests)


@pytest.mark.parametrize(('text', 'name'), [
    ('一款是插花用小花瓶。', '云白陶瓷花瓶'),
    ('可考虑一款大号花瓶。', '云白陶瓷花瓶'),
    ('这是薄键盘。', '桌面机械键盘'),
    ('这是宽支架。', '折叠支架'),
    ('这是厚靠枕。', '布艺靠枕'),
    ('这是短雨伞。', '晴雨伞'),
    ('材质未知但这是小花瓶。', '云白陶瓷花瓶'),
    ('这是小花瓶而填充信息未知。', '云白陶瓷花瓶'),
    ('这款并非不是小花瓶。', '云白陶瓷花瓶'),
])
def test_attributive_dimensions_require_same_product_evidence(text: str, name: str) -> None:
    assert _unsupported_text(text, [{'name': name, 'description': '公开用途说明。'}], {})


@pytest.mark.parametrize('text', [
    '这款花瓶的尺寸尚未提供。',
    '不能说这是小花瓶。',
    '没有依据说这是小花瓶。',
    '这款是否属于小花瓶尚不清楚。',
    '小花瓶的说法没有依据。',
    '如果你需要小花瓶，请先核对尺寸。',
    '一款是插花用花瓶。',
])
def test_unknown_denial_and_user_requirement_do_not_assert_size(text: str) -> None:
    assert not _unsupported_text(text, [VASE], {})


def test_size_evidence_and_real_names_are_subject_bound() -> None:
    supported = {**VASE, 'description': '适合单枝花材的小号花瓶。'}
    assert not _unsupported_text('这款是小花瓶。', [supported], {})
    named = {**VASE, 'name': '小满陶瓷花瓶', 'description': '适合单枝花材。'}
    assert not _unsupported_text('可考虑小满陶瓷花瓶。', [named], {})
    assert _unsupported_text('这是一款小花瓶。', [named], {})
    other = {**supported, 'name': '青瓷花瓶', 'product_id': '40000000-0000-4000-8000-000000000001'}
    assert _unsupported_text('陶瓷花瓶是小花瓶。', [VASE, other], {})
    assert not _unsupported_text('青瓷花瓶是小花瓶。', [VASE, other], {})
    assert not _unsupported_text('第二款是小花瓶。', [VASE, other], {})
    assert _unsupported_text('第一款是小花瓶。', [VASE, other], {})


@pytest.mark.asyncio
async def test_supported_size_keeps_captured_intro_and_legitimate_conditional_reasons() -> None:
    output = copy.deepcopy(F['derived_tool_output'])
    output['items'][1]['description'] += '这是适合单枝花材的小号花瓶。'
    result, provider, executor = await recorded(F['provider_answer'], output)
    task = task_of(result.presentation)
    assert task.outcome == 'verified' and task.answer_origin == 'grounded'
    assert task.summary == ENVELOPE['content']
    assert [rec.reason for rec in task.recommendations] == [
        rec['reason'] for rec in ENVELOPE['recommendations']
    ]
    assert len(provider.requests) == 2 and len(executor.calls) == 1


@pytest.mark.asyncio
async def test_bad_reason_is_not_silently_reworded_as_a_verified_original() -> None:
    bad = copy.deepcopy(ENVELOPE)
    bad['content'] = '以下两款按公开用途供你比较。'
    bad['recommendations'][1]['reason'] = '这是小花瓶。'
    # Existing correction policy is one extra answer; it is not a second retrieval.
    provider = ScriptedModelProvider([
        ModelToolCall(request=ToolCallRequest.model_validate(F['tool_request'])),
        ModelAnswer(content=json.dumps(bad, ensure_ascii=False)),
        ModelAnswer(content=json.dumps(bad, ensure_ascii=False)),
    ])
    executor = OfflineExecutor(copy.deepcopy(F['derived_tool_output']))
    runtime = AgentRuntime(model_provider=provider,
        context_builder=ContextBuilder('Use only supplied tools.'),
        tool_executor=cast(ToolExecutor, executor),
        options=AgentRuntimeOptions(6, 5, 10, 2, 20000,
            shopping_dialogue_v2_enabled=True, shopping_decision_version=2))
    result = await runtime.run(run_id=UUID(F['run_id']), user_message=F['message'],
        task_mode='shopping', reasoning_effort='high',
        references=SessionReferences(selected_task='shopping'), tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert len(provider.requests) == result.model_steps == 3
    assert len(executor.calls) == 1
    assert '小花瓶' not in result.answer
    assert task_of(result.presentation).answer_origin == 'fallback'
    correction = provider.requests[2].messages[0]
    assert isinstance(correction, SystemMessage)
    assert '小花瓶' in correction.content


@pytest.mark.parametrize(('text', 'supported', 'unsupported'), [
    ('如果你需要小花瓶，请先核对尺寸。', False, False),
    ('如果你需要小花瓶，可考虑这款；公开介绍适合单枝花材，尺寸尚未提供。', False, True),
    ('如果你需要小花瓶，可考虑这款。', True, False),
    ('如果你需要小花瓶，这款很合适。', False, True),
    ('如果你需要小花瓶，这款是否合适还不能确认。', False, False),
    ('如果你需要小花瓶，不建议选择这款。', False, False),
])
def test_review_i1_requirement_is_not_a_claim_but_recommending_a_match_is(
    text: str, supported: bool, unsupported: bool,
) -> None:
    product = {**VASE, 'description': '适合单枝花材的小号花瓶。'} if supported else VASE
    assert _unsupported_text(text, [product], {}) is unsupported


@pytest.mark.parametrize(('description', 'unsupported'), [
    ('适合单枝花材的陶瓷花瓶。', True),
    ('适合单枝花材的小号花瓶。', True),
    ('这款不是小号花瓶。', False),
])
def test_review_i2_negative_size_fact_requires_matching_negative_evidence(
    description: str, unsupported: bool,
) -> None:
    assert _unsupported_text(
        '这款不是小花瓶。', [{**VASE, 'description': description}], {},
    ) is unsupported
    assert not _unsupported_text('不能确认它是小花瓶。', [VASE], {})
    assert not _unsupported_text('没有依据说这是小花瓶。', [VASE], {})


@pytest.mark.parametrize('text', [
    '可把亚麻靠枕与小花瓶搭配摆放。',
    '可在亚麻靠枕旁摆放小花瓶。',
])
@pytest.mark.parametrize('supported', [False, True])
def test_review_i3_modified_noun_is_not_the_unrelated_prior_subject(
    text: str, supported: bool,
) -> None:
    vase = {**VASE, 'description': '适合单枝花材的小号花瓶。'} if supported else VASE
    cushion = F['derived_tool_output']['items'][0]
    assert _unsupported_text(text, [cushion, vase], {}) is not supported
    # A conflicting ordinal still cannot borrow the other object's size evidence.
    assert _unsupported_text('第一款是小花瓶。', [cushion, vase], {})


@pytest.mark.parametrize(('text', 'unsupported'), [
    ('可以把第1款靠枕与第2款小花瓶搭配摆放。', False),
    ('可以把第1款靠枕与第1款小花瓶搭配摆放。', True),
])
def test_review_i3_ordinal_binds_its_local_modified_noun(
    text: str, unsupported: bool,
) -> None:
    cushion = F['derived_tool_output']['items'][0]
    vase = {**VASE, 'description': '适合单枝花材的小号花瓶。'}
    assert _unsupported_text(text, [cushion, vase], {}) is unsupported


@pytest.mark.parametrize(('tail', 'unsupported'), [
    ('不能确认这款很合适。', False),
    ('无法判断这款很合适。', False),
    ('这款合适与否尚不清楚。', False),
    ('这款合适与否不详。', False),
    ('尺寸未知但这款很合适。', True),
    ('这款很合适，颜色未知。', True),
    ('不能确认这款很合适，但推荐这款。', True),
])
def test_review_r2_uncertainty_binds_the_choice_predicate_only(
    tail: str, unsupported: bool,
) -> None:
    assert _unsupported_text('如果你需要小花瓶，' + tail, [VASE], {}) is unsupported
