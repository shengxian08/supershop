"""Reproduce actual public holdout failures without model or business requests."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.interaction import (
    InteractionDecision,
    original_product_list_requested,
    product_ordinal_position,
)
from ecommerce_agent.agent.runtime.shopping_answers import (
    _unsupported_text,
    previous_outcome,
    verify_shopping_answer,
)
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.presentation.models import Presentation, ProductDetailBlock
from ecommerce_agent.sessions.models import SessionOwner
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess, to_json_object
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import _SequenceProvider
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/v43_public_blind_failures.json')
                     .read_text(encoding='utf-8'))


def prior(key: str = 'office') -> tuple[Presentation, SessionReferences]:
    presentation = Presentation.model_validate(FIXTURE['cases'][key]['previous'])
    saved = previous_outcome(presentation)
    assert saved is not None
    return presentation, SessionReferences.model_validate({
        'selected_task': 'shopping', 'selected_constraints': saved.constraints,
        'preference_fields': saved.preference_fields,
        'candidate_product_ids': tuple(r.product_id for r in saved.recommendations),
        'recommendation_source_run_id': saved.recommendation_source_run_id,
    })


def category_request(message: str, category: str | None, *, delta: bool = True) -> ToolCallRequest:
    return ToolCallRequest(tool_call_id='category', name='search_products_filtered',
        arguments=to_json_object({'category': category, 'limit': 20, 'dialogue': {
            'intent': 'recommend', 'updates': {'category': category} if delta else {},
            'evidence': {}, 'evidence_source': 'current_user_message',
        }}))


@pytest.mark.parametrize('message', [
    FIXTURE['cases']['category']['message'], '先看几样家里平时能用的东西。',
    '我只是日常办公，不要把日常当作分类限制。',
    '只推荐日常用的东西。',
])
def test_general_life_purpose_does_not_authorize_a_hard_catalog_category(message: str) -> None:
    decision = DialogueDecision(message, 'shopping', SessionReferences(), shopping_v2=True)
    decision.activate_semantic_authority()
    with pytest.raises(ValueError, match='category'):
        decision.prepare(category_request(message, 'daily'))
    assert 'category' not in decision.constraints


@pytest.mark.parametrize(('message', 'category'), [
    ('只看日用类商品。', 'daily'), ('推荐数码分类中的东西。', 'digital'),
    ('分类限定为home。', 'home'), ('只看other分类。', 'other'),
])
def test_explicit_current_catalog_classification_is_still_preserved(
    message: str, category: str,
) -> None:
    decision = DialogueDecision(message, 'shopping', SessionReferences(), shopping_v2=True)
    decision.activate_semantic_authority()
    prepared = decision.prepare(category_request(message, category))
    assert prepared.arguments['category'] == category
    assert decision.constraints['category'] == category


def test_even_temporary_tool_arguments_cannot_add_an_unquoted_hard_category() -> None:
    message = '给三样办公用品。'
    decision = DialogueDecision(message, 'shopping', SessionReferences(), shopping_v2=True)
    decision.activate_semantic_authority()
    with pytest.raises(ValueError, match=r'category|hard'):
        decision.prepare(category_request(message, 'daily', delta=False))


def test_wrong_catalog_value_cannot_borrow_another_categories_literal_quote() -> None:
    message = '只看数码类商品。'
    decision = DialogueDecision(message, 'shopping', SessionReferences(), shopping_v2=True)
    decision.activate_semantic_authority()
    with pytest.raises(ValueError, match='category'):
        decision.prepare(category_request(message, 'daily'))


def test_unavailable_recommendation_does_not_discard_the_last_explicitly_displayed_ids() -> None:
    previous, refs = prior()
    _text, unknown = verify_shopping_answer('{', (), intent='revise_recommendation',
        constraints={'use_case': 'office'}, preference_fields=('use_case',), previous=previous)
    updated = project_references(refs, Presentation(blocks=(unknown,)))
    assert updated.candidate_product_ids == refs.candidate_product_ids
    assert updated.recommendation_source_run_id is None
    assert not updated.candidates_truncated


def test_constraint_only_explanation_does_not_invalidate_the_last_real_set() -> None:
    previous, refs = prior()
    _text, requirements = verify_shopping_answer('{}', (), intent='recommend',
        constraints={'use_case': 'office'}, preference_fields=('use_case',),
        previous=previous, answer_scope='constraints')
    updated = project_references(refs, Presentation(blocks=(requirements,)))
    assert updated.candidate_product_ids == refs.candidate_product_ids
    assert updated.recommendation_source_run_id == refs.recommendation_source_run_id


@pytest.mark.asyncio
@pytest.mark.parametrize('constraint_only', [False, True])
async def test_latest_attempt_precedes_an_older_pointed_recommendation(
    constraint_only: bool,
) -> None:
    previous, refs = prior()
    old = SimpleNamespace(id=refs.recommendation_source_run_id,
                          presentation=previous.model_dump(mode='json'), content='older answer')
    if constraint_only:
        _text, task = verify_shopping_answer('{}', (), intent='recommend', constraints={},
                                             answer_scope='constraints')
        latest = Presentation(blocks=(task,)).model_dump(mode='json')
    else:
        latest = FIXTURE['cases']['office']['presentation']
    newest = SimpleNamespace(id=uuid4(), presentation=latest, content='new unavailable attempt')

    class Rows:
        def first(self) -> Any:
            return old

        def __iter__(self) -> Any:
            return iter((newest, old))

    database = AsyncMock(spec=AsyncSession)
    database.execute.return_value = Rows()
    store = object.__new__(PostgresSessionStore)
    restored = await store._previous_recommendation(database,
        SessionOwner(uuid4(), uuid4(), 'synthetic-owner'), uuid4(),
        source_run_id=refs.recommendation_source_run_id)
    assert (restored is not None) is constraint_only


@pytest.mark.parametrize('word', ['头一款', '头一件', '首款', '首位', '开头那件'])
def test_first_alias_is_a_position_in_the_supplied_complete_list(word: str) -> None:
    assert product_ordinal_position('查看' + word + '详情', 3) == (True, 0)


def test_actual_first_and_last_comparison_uses_both_displayed_positions() -> None:
    case = FIXTURE['cases']['relative_compare']
    _previous, refs = prior('relative_compare')
    request = ToolCallRequest.model_validate(next(e['request'] for e in case['public_events']
                                                  if e['kind'] == 'tool'))
    decision = InteractionDecision(case['message'], 'shopping', refs, read_product_ordinals=True)
    decision.confirm_read_intent('compare')
    prepared = decision.prepare(request)
    actual = prepared.arguments['product_ids']
    assert isinstance(actual, (list, tuple))
    assert tuple(actual) == (
        str(refs.candidate_product_ids[0]), str(refs.candidate_product_ids[-1]))


def test_replacement_list_anchor_is_not_the_later_comparison_subset() -> None:
    assert original_product_list_requested('回到刚才换过后的三件清单，打开排在第二件的详情。')


@pytest.mark.asyncio
@pytest.mark.parametrize(('scope', 'has_source'), [
    ('recommendation', False), ('recommendation', True), ('comparison', False),
])
async def test_runtime_uses_only_the_explicitly_requested_real_list(
    scope: str, has_source: bool,
) -> None:
    previous, refs = prior()
    ordered = refs.candidate_product_ids
    refs = refs.model_copy(update={'candidate_product_ids': (ordered[0], ordered[2])})
    message = ('回到刚才换过后的三件清单，打开排在第二件的详情。'
               if scope == 'recommendation' else '查看刚才比较的第二款详情。')
    target = ordered[1] if scope == 'recommendation' else ordered[2]
    product = copy.deepcopy(FIXTURE['catalog'][str(target)])
    tool = StubTool('get_product_detail', output=product)
    provider = _SequenceProvider(ModelToolCall(request=ToolCallRequest(
        tool_call_id='current-detail', name='get_product_detail', arguments=to_json_object({
            'product_id': str(ordered[2]), 'dialogue': {
                'intent': 'product_detail', 'updates': {}, 'evidence': {},
                'evidence_source': 'current_user_message', 'selection': 'read',
            },
        }))), ModelAnswer(content=json.dumps({'outcome': 'needs_input',
            'content': '无法对应你指定的那份清单，请确认来源。', 'facts': [],
            'recommendations': [], 'clarification_fields': ['selection']})))
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             max_answer_bytes=32768)
    agent._tool_executor = ToolExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=message, task_mode='shopping',
        references=refs, previous_recommendation=previous if has_source else None,
        tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    details = [b.data.product_id for b in result.presentation.blocks
               if isinstance(b, ProductDetailBlock)]
    if scope == 'recommendation' and not has_source:
        assert not tool.calls and not details
    else:
        assert len(tool.calls) == 1 and details == [target]


@pytest.mark.parametrize('attempt', [0, 1])
def test_actual_comparison_reasons_keep_their_own_subject_even_with_generic_category_words(
    attempt: int,
) -> None:
    case = FIXTURE['cases']['comparison']
    request = copy.deepcopy(next(e['request'] for e in case['public_events']
                                 if e['kind'] == 'tool'))
    request['arguments'].pop('dialogue', None)
    approved = ToolCallRequest.model_validate(request)
    reconstructed = copy.deepcopy(case['observations_reconstructed'][0])
    result = ToolSuccess(tool_call_id=approved.tool_call_id,
        tool_name=approved.name, output=to_json_object(reconstructed['output']))
    answer = [e['content'] for e in case['public_events'] if e['kind'] == 'answer'][attempt]
    task = next(b['data'] for b in case['presentation']['blocks'] if b['kind'] == 'agent_task')
    _text, checked = verify_shopping_comparison(answer, (result,),
        constraints=task['constraints'], requests=(approved,))
    assert checked.data.comparison_details is not None, checked.data.issues
    assert checked.data.answer_origin == 'grounded'


@pytest.mark.parametrize('joint', [
    '两款都不支持主动降噪。', '两款重量均为210克。', '两者续航都是32小时。',
])
def test_one_item_reason_cannot_assert_its_own_value_for_the_other_item(joint: str) -> None:
    case = FIXTURE['cases']['comparison']
    request = copy.deepcopy(next(e['request'] for e in case['public_events']
                                 if e['kind'] == 'tool'))
    request['arguments'].pop('dialogue', None)
    approved = ToolCallRequest.model_validate(request)
    result = ToolSuccess(tool_call_id=approved.tool_call_id, tool_name=approved.name,
        output=to_json_object(copy.deepcopy(case['observations_reconstructed'][0]['output'])))
    answer = json.loads([e['content'] for e in case['public_events'] if e['kind'] == 'answer'][1])
    answer['comparison']['groups'][0]['items'][0]['reason'] = joint
    _text, checked = verify_shopping_comparison(json.dumps(answer, ensure_ascii=False),
        (result,), constraints={}, requests=(approved,))
    assert checked.data.comparison_details is None


@pytest.mark.parametrize(('wording', 'unsupported'), [
    ('如果你不希望耳朵被包住，这款头戴耳机可考虑。', True),
    ('如果不想包耳，可考虑这款。', True),
    ('这款不会包住耳朵，适合不想包耳的人。', True),
    ('耳朵是否会被包住尚未提供，需要先核对。', False),
    ('如果不想包耳，请先核对佩戴结构。', False),
    ('如果不想包耳，这款不适合直接推荐。', False),
    ('如果不想包耳，不要推荐这款。', False),
    ('如果不想包耳，不应直接推荐这款。', False),
])
def test_anatomical_fit_requires_its_own_public_source(wording: str, unsupported: bool) -> None:
    case = FIXTURE['cases']['coverage']
    task = next(b['data'] for b in case['presentation']['blocks'] if b['kind'] == 'agent_task')
    identity = task['recommendations'][1]['product_id']
    subject = copy.deepcopy(FIXTURE['catalog'][identity])
    subject.update({'specifications.' + k: v for k, v in subject['specifications'].items()})
    assert _unsupported_text(wording, [cast(dict[str, object], subject)],
                             task['constraints']) is unsupported
