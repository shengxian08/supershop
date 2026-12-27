"""Default size applies to recommendations; a genuine shortage stays explicit."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from typing import cast
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
)
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.commerce.shopping import ProductFilter
from ecommerce_agent.presentation.models import ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolCallRequest,
    ToolDefinition,
    to_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS, observation

MESSAGE = "预算200元以内，请推荐商品。"
CONSTRAINTS: dict[str, JsonValue] = {"currency": "CNY", "max_price_minor": 20000}
PUBLIC = observation().model_dump(mode="json")["output"]
OUTPUT: dict[str, JsonValue] = {"items": PUBLIC["items"][:3], "has_more": False}


class Search(StubTool):
    @property
    def definition(self) -> ToolDefinition:
        return super().definition.model_copy(update={
            "read_only": True,
            "input_schema": to_json_object(ProductFilter.model_json_schema()),
        })


def _metadata(
    updates: dict[str, JsonValue] | None = None, *, intent: str = "recommend",
) -> dict[str, JsonValue]:
    return {"intent": intent, "updates": updates or {}, "evidence": {},
            "evidence_source": "current_user_message"}


def _search_call(
    *, requested: int | None = None, intent: str = "recommend", terms: tuple[str, ...] = (),
) -> ModelToolCall:
    updates = dict(CONSTRAINTS)
    if requested is not None:
        updates["requested_count"] = requested
    return ModelToolCall(request=ToolCallRequest(
        tool_call_id="search", name="search_products_filtered",
        arguments=to_json_object({"query": "", "query_terms": list(terms),
                                  "dialogue": _metadata(updates, intent=intent)}),
    ))


def _answer(
    indices: tuple[int, ...], *, content: str = "以下商品可供参考。",
    metadata: dict[str, JsonValue] | None = None,
) -> ModelAnswer:
    payload: dict[str, object] = {
        "outcome": "answer", "content": content, "facts": [],
        "recommendations": [
            {"product_id": PUBLIC["items"][i]["product_id"],
             "reason": f"公开名称为{PUBLIC['items'][i]['name']}。",
             "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.name"}]}
            for i in indices
        ],
    }
    if metadata is not None:
        payload["dialogue"] = metadata
    return ModelAnswer(content=json.dumps(payload, ensure_ascii=False))


async def _run(
    responses: list[ModelResponse], *, message: str = MESSAGE,
    output: dict[str, JsonValue] | None = None,
) -> tuple[AgentRunSuccess, ScriptedModelProvider, Search]:
    provider = ScriptedModelProvider(responses)
    search = Search("search_products_filtered", output=copy.deepcopy(
        OUTPUT if output is None else output))
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True,
                             run_timeout_seconds=10, model_timeout_seconds=2,
                             max_answer_bytes=32768)
    agent._tool_executor = ToolExecutor(ToolRegistry((search,)), ToolExecutorOptions(2, 65536))
    result = await agent.run(run_id=RUN_ID, user_message=message, task_mode="shopping",
                             tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None
    return result, provider, search


def _task(result: AgentRunSuccess) -> TaskOutcome:
    assert result.presentation is not None
    return next(b.data for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))


def _card_ids(result: AgentRunSuccess) -> tuple[UUID, ...]:
    assert result.presentation is not None
    return tuple(p.product_id for b in result.presentation.blocks
                 if isinstance(b, ProductSearchBlock) for p in b.data.items)


def _current(request: ModelRequest) -> dict[str, JsonValue]:
    system = request.messages[0]
    assert isinstance(system, SystemMessage)
    return cast(dict[str, JsonValue], json.loads(
        system.content.split("CURRENT_DIALOGUE_DATA: ", 1)[1].splitlines()[0]))


def _assert_read(
    provider: ScriptedModelProvider, search: Search, *, requested: int | None = None,
    complete: bool = True, request_index: int = 1,
    terms: tuple[str, ...] = (),
) -> None:
    assert len(search.calls) == 1
    arguments = search.calls[0][1]
    assert ProductFilter.model_validate(arguments) == ProductFilter.model_validate({
        **CONSTRAINTS, "limit": 20, "query_terms": terms,
    })
    assert "requested_count" not in arguments and "dialogue" not in arguments
    request = provider.requests[request_index]
    current = _current(request)
    assert current["semantic_confirmed"] is True
    assert current["constraints"] == CONSTRAINTS
    assert current["requested_count"] == requested
    assert bool(not request.tools) is complete


def _assert_count_not_persisted(result: AgentRunSuccess, provider: ScriptedModelProvider) -> None:
    assert "requested_count" not in _task(result).constraints
    assert result.presentation is not None
    saved = project_references(provider.requests[0].references, result.presentation)
    assert "requested_count" not in (saved.selected_constraints or {})


@pytest.mark.asyncio
async def test_complete_default_two_uses_the_existing_single_correction_to_publish_three() -> None:
    result, provider, search = await _run([
        _search_call(), _answer((0, 1)), _answer((0, 1, 2)),
    ])
    _assert_read(provider, search)
    assert len(provider.requests) == result.model_steps == 3
    assert result.tool_calls == 1 and provider.remaining == 0
    correction = provider.requests[-1].messages[0]
    assert isinstance(correction, SystemMessage) and "数量" in correction.content
    assert not provider.requests[-1].tools
    assert _current(provider.requests[-1])["requested_count"] is None
    task = _task(result)
    assert task.outcome == "verified" and task.answer_origin == "grounded", task.issues
    assert tuple(r.product_id for r in task.recommendations) == _card_ids(result) == IDS[:3]
    _assert_count_not_persisted(result, provider)


@pytest.mark.asyncio
async def test_complete_default_three_finishes_after_two_steps_and_one_read() -> None:
    result, provider, search = await _run([_search_call(), _answer((0, 1, 2))])
    _assert_read(provider, search)
    assert len(provider.requests) == result.model_steps == 2 and result.tool_calls == 1
    task = _task(result)
    assert task.outcome == "verified" and not task.issues
    assert tuple(r.product_id for r in task.recommendations) == _card_ids(result) == IDS[:3]
    _assert_count_not_persisted(result, provider)


@pytest.mark.asyncio
async def test_explicit_two_takes_precedence_over_the_default_three() -> None:
    result, provider, search = await _run(
        [_search_call(requested=2), _answer((0, 1))],
        message="预算200元以内，请推荐两件商品。")
    _assert_read(provider, search, requested=2)
    assert len(provider.requests) == result.model_steps == 2 and result.tool_calls == 1
    task = _task(result)
    assert task.outcome == "verified" and not task.issues
    assert tuple(r.product_id for r in task.recommendations) == _card_ids(result) == IDS[:2]
    _assert_count_not_persisted(result, provider)


@pytest.mark.asyncio
async def test_spent_correction_leaves_unknown_current_facts_without_another_request() -> None:
    bad = _search_call().request.model_dump(mode="json")
    bad["tool_call_id"] = "invalid-current-quote"
    bad["arguments"]["dialogue"]["evidence"] = {"max_price_minor": "不在用户原文中的引文"}
    result, provider, search = await _run([
        ModelToolCall(request=ToolCallRequest.model_validate(bad)),
        _search_call(), _answer((0, 1)),
    ])
    _assert_read(provider, search, request_index=2)
    assert len(provider.requests) == result.model_steps == 3 and result.tool_calls == 1
    assert provider.remaining == 0
    task = _task(result)
    assert task.outcome == "unknown" and not task.recommendations
    assert task.answer_origin == "fallback" and not _card_ids(result)
    assert any("数量" in issue for issue in task.issues)
    assert 1 <= len(task.facts) <= 6
    for fact in task.facts:
        assert fact.tool_call_id == "search" and fact.tool_name == "search_products_filtered"
        assert fact.product_id in IDS[:3]
        value: JsonValue = OUTPUT
        for segment in fact.path.removeprefix("output.").split("."):
            assert isinstance(value, (dict, list))
            value = value[int(segment)] if isinstance(value, list) else value[segment]
        assert type(value) is type(fact.value) and value == fact.value
    _assert_count_not_persisted(result, provider)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["incomplete", "discovery", "shortage"])
async def test_default_size_and_disclosed_shortage_follow_current_known_candidates(
    scope: str,
) -> None:
    output = copy.deepcopy(OUTPUT)
    terms: tuple[str, ...] = ()
    if scope == "incomplete":
        output["has_more"] = True
        opening = "先列出本次已核实的两件商品供参考。"
    elif scope == "discovery":
        terms = tuple(str(PUBLIC["items"][i]["name"]) for i in range(3))
        opening = "先列出两件商品。"
    else:
        opening = "本次能核实符合预算的候选只有两件，先列出这两件。"
        output["items"] = tuple(cast(list[JsonValue], output["items"])[:2])
    responses: list[ModelResponse] = [_search_call(terms=terms), _answer((0, 1), content=opening)]
    if scope != "shortage":
        responses.append(_answer((0, 1, 2)))
    result, provider, search = await _run(responses, output=output)
    _assert_read(provider, search, complete=False, terms=terms)
    assert len(provider.requests) == result.model_steps == (2 if scope == "shortage" else 3)
    assert result.tool_calls == 1
    task = _task(result)
    assert task.outcome == "verified", task.issues
    count = 2 if scope == "shortage" else 3
    assert tuple(r.product_id for r in task.recommendations) == _card_ids(result) == IDS[:count]
    system = provider.requests[1].messages[0]
    assert isinstance(system, SystemMessage) and "已有足够合格商品" not in system.content
    if scope == "shortage":
        assert PUBLIC["items"][2]["name"] not in result.answer
        assert "少于默认3" in result.answer
    _assert_count_not_persisted(result, provider)


@pytest.mark.asyncio
async def test_a_later_metadata_change_invalidates_the_old_completion_proof() -> None:
    result, provider, search = await _run([
        _search_call(),
        _answer((0,), metadata=_metadata({"max_price_minor": 10000})),
    ], message="预算先按200元以内，最终100元以内，请推荐商品。")
    _assert_read(provider, search)
    assert len(provider.requests) == result.model_steps == 2 and result.tool_calls == 1
    task = _task(result)
    assert task.constraints == {"currency": "CNY", "max_price_minor": 10000}
    assert task.outcome == "verified", task.issues
    assert tuple(r.product_id for r in task.recommendations) == _card_ids(result) == IDS[:1]
    _assert_count_not_persisted(result, provider)


@pytest.mark.asyncio
async def test_complete_empty_needs_input_uses_the_same_single_correction_to_publish_three(
) -> None:
    result, provider, search = await _run([
        _search_call(),
        ModelAnswer(content=json.dumps({
            "outcome": "needs_input", "content": "还需要确认喜好。", "recommendations": [],
        }, ensure_ascii=False)),
        _answer((0, 1, 2)),
    ])
    _assert_read(provider, search)
    assert len(provider.requests) == result.model_steps == 3
    assert result.tool_calls == 1 and provider.remaining == 0
    assert not provider.requests[-1].tools
    assert _current(provider.requests[-1])["requested_count"] is None
    task = _task(result)
    assert task.outcome == "verified" and task.answer_origin == "grounded", task.issues
    assert tuple(r.product_id for r in task.recommendations) == _card_ids(result) == IDS[:3]
    _assert_count_not_persisted(result, provider)
