"""One executed PUBLIC request; all continuations and contrast cases are controlled offline."""
# ruff: noqa: RUF001
import base64
import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.commerce.shopping import ProductFilter
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import JsonValue, ToolCallRequest
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_default_count_v47 import Search
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v57_public_daily_category.json')
                     .read_text(encoding='utf-8'))


def decision(message: str, refs: SessionReferences | None = None) -> DialogueDecision:
    result = DialogueDecision(message, 'shopping', refs or SessionReferences(),
                              shopping_v2=True, decision_version=2)
    result.activate_semantic_authority()
    return result


def request(category: str, quote: str | None, **updates: object) -> ToolCallRequest:
    payload = copy.deepcopy(FIXTURE['first_request'])
    payload['arguments']['category'] = category
    metadata = payload['arguments']['dialogue']
    metadata['updates'] = {'category': category, **updates}
    metadata['evidence'] = {'category': quote} if quote is not None else {}
    metadata.pop('evidence_source')
    return ToolCallRequest.model_validate(payload)


def test_original_first_request_is_preserved_and_prepares_daily_filter_without_correction() -> None:
    provenance = FIXTURE['provenance']
    assert json.loads(base64.b64decode(provenance['raw_first_request_json_utf8_base64'])) == (
        FIXTURE['first_request'])
    assert json.loads(base64.b64decode(provenance['raw_message_json_token_utf8_base64'])) == (
        FIXTURE['user_message'])
    current = decision(FIXTURE['user_message'])
    prepared = current.prepare(ToolCallRequest.model_validate(FIXTURE['first_request']))
    assert ProductFilter.model_validate(prepared.arguments).category == 'daily'
    assert current.constraints == {'category': 'daily'}
    assert current.requested_count == 3 and current.semantic_confirmed
    assert current.count_mode == 'specified' and current.intent == 'recommend'


@pytest.mark.parametrize(('message', 'category'), [
    ('帮我选些日用品。', 'daily'), ('看看日用商品。', 'daily'),
    ('想买数码产品。', 'digital'), ('数码设备给我几款。', 'digital'),
    ('想挑家居用品。', 'home'), ('推荐家居商品。', 'home'),
    ('看看其他商品。', 'other'),
    ('之前看数码。现在想挑日用品。', 'daily'),
])
def test_ordinary_explicit_merchandise_scope_accepts_model_category(
    message: str, category: str,
) -> None:
    current = decision(message)
    prepared = current.prepare(request(category, message))
    assert prepared.arguments['category'] == current.constraints['category'] == category


@pytest.mark.parametrize('message', [
    '推荐日常用的东西。', '想买平时用的东西。', '我想日常办公用。',
    '给些日用的东西。', '只推荐日常用的东西。',
])
def test_general_daily_purpose_is_not_merchandise_scope(message: str) -> None:
    current = decision(message)
    with pytest.raises(ValueError, match='category'):
        current.prepare(request('daily', message))
    assert current.constraints == {} and not current.semantic_confirmed


@pytest.mark.parametrize(('message', 'quote'), [
    ('不想挑日用品。', '想挑日用品'),
    ('不是想挑日用品。', '想挑日用品'),
    ('想挑日用品这句话不是我的要求。', '想挑日用品'),
    ('日用品不需要。', '日用品'),
    ('以前想挑日用品。', '想挑日用品'),
    ('上次说过，想挑日用品。', '想挑日用品'),
    ('同事说想挑日用品。', '想挑日用品'),
    ('同事说，想挑日用品。', '想挑日用品'),
    ('假设想挑日用品。', '想挑日用品'),
    ('如果有空，想挑日用品。', '想挑日用品'),
    ('取消日用品范围。', '日用品'),
    ('不要只看日用类商品。', '只看日用类商品'),
    ('同事说，只看日用类商品。', '只看日用类商品'),
    ('想挑数码产品。', '想挑数码产品'),
])
def test_cropped_quote_cannot_authorize_negated_noncurrent_or_wrong_scope(
    message: str, quote: str,
) -> None:
    current = decision(message)
    with pytest.raises(ValueError, match='category'):
        current.prepare(request('daily', quote))
    assert current.constraints == {} and not current.semantic_confirmed


@pytest.mark.parametrize(('category', 'quote'), [
    ('daily', None), ('daily', '上次挑日用品'), ('not-a-category', '想挑日用品'),
])
def test_bad_category_evidence_rolls_back_other_updates(category: str, quote: str | None) -> None:
    refs = SessionReferences(selected_task='shopping',
                             selected_constraints={'max_price_minor': 20000, 'currency': 'CNY'})
    current = decision(FIXTURE['user_message'], refs)
    before = current._decision_state()
    # budget removal sorts before category validation, so failure must undo it too.
    payload = request(category, quote, max_price_minor=None).model_dump(mode='json')
    payload['arguments']['dialogue']['evidence']['max_price_minor'] = '不设价格上限'
    with pytest.raises(ValueError):
        current.prepare(ToolCallRequest.model_validate(payload))
    assert current._decision_state() == before


def test_explicit_category_removal_remains_model_authorized() -> None:
    current = decision('撤掉日用品范围。', SessionReferences(
        selected_task='shopping', selected_constraints={'category': 'daily'}))
    payload = request('daily', '撤掉日用品范围').model_dump(mode='json')
    payload['arguments'].pop('category')
    payload['arguments']['dialogue']['updates'] = {'category': None}
    current.prepare(ToolCallRequest.model_validate(payload))
    assert current.constraints == {} and current.semantic_confirmed


def controlled_answer(items: list[dict[str, Any]]) -> ModelAnswer:
    """Derived answer, never a claim that the original model emitted this continuation."""
    call_id = FIXTURE['first_request']['tool_call_id']
    return ModelAnswer(content=json.dumps({
        'outcome': 'answer', 'content': '以下商品可供参考。', 'facts': [],
        'recommendations': [
            {'product_id': item['product_id'], 'reason': f"公开名称为{item['name']}。",
             'fact_refs': [{'tool_call_id': call_id, 'path': f'items.{i}.name'}]}
            for i, item in enumerate(items[:3])],
    }, ensure_ascii=False))


@pytest.mark.asyncio
async def test_controlled_runtime_persists_daily_scope_and_later_budget_count_edits() -> None:
    # No authentic first-tool result exists. The catalog-derived output and answer are stubs.
    items = [{**item, 'available': 10} for item in FIXTURE['derived_catalog_items']]
    provider = _SequenceProvider(
        ModelToolCall(request=ToolCallRequest.model_validate(FIXTURE['first_request'])),
        controlled_answer(items))
    search = Search('search_products_filtered', output=cast(
        dict[str, JsonValue], {'items': items, 'has_more': False}))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             shopping_decision_version=2, max_answer_bytes=32768)
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(2, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=FIXTURE['user_message'],
                             task_mode='shopping', tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.model_steps == 2 and result.tool_calls == 1 and len(search.calls) == 1
    assert search.calls[0][1]['category'] == 'daily'
    assert 'dialogue' not in search.calls[0][1] and 'requested_count' not in search.calls[0][1]
    assert result.presentation is not None
    # Round-trip the durable representation rather than checking only the live object.
    persisted = Presentation.model_validate_json(result.presentation.model_dump_json())
    task = next(b.data for b in persisted.blocks if isinstance(b, TaskOutcomeBlock))
    assert task.outcome == 'verified', task.issues
    assert task.constraints == {'category': 'daily'}
    assert len(task.recommendations) == task.requested_recommendation_count == 3
    assert task.recommendation_count_mode == 'specified'
    assert all(tool.read_only
               for model_request in provider.requests for tool in model_request.tools)
    refs = project_references(SessionReferences(), persisted)
    assert refs.selected_constraints == {'category': 'daily'}
    assert refs.requested_recommendation_count == 3
    followup = decision('预算改为200元以内，数量改为两款。', refs)
    payload = copy.deepcopy(FIXTURE['first_request'])
    payload['arguments'] = {'dialogue': {
        **payload['arguments']['dialogue'], 'intent': 'recommend',
        'updates': {'max_price_minor': 20000, 'requested_count': 2},
        'evidence': {'max_price_minor': '200元以内', 'requested_count': '两款'},
    }}
    prepared = followup.prepare(ToolCallRequest.model_validate(payload))
    assert prepared.arguments['category'] == 'daily'
    assert prepared.arguments['max_price_minor'] == 20000 and followup.requested_count == 2
    assert followup.constraints == {
        'category': 'daily', 'max_price_minor': 20000, 'currency': 'CNY',
    }
