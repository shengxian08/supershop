# ruff: noqa: RUF001
"""Bounded recovery keeps shopping facts, usage, and authorization intact."""

import json
from dataclasses import replace

import httpx
import pytest
from pydantic import SecretStr

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext, to_mutable_json_object
from tests.agent.runtime.test_dialogue_runtime import Search
from tests.agent.runtime.test_format_regeneration_runtime import (
    CONTEXT,
    FIRST_USAGE,
    OPTIONS,
    RUN_ID,
    SECOND_USAGE,
    _canonical_dialogue,
    _expected_usage,
    _format_error,
    _runtime,
    _SequenceProvider,
)
from tests.agent.runtime.test_runtime import runtime
from tests.agent.runtime.test_shopping_dialogue_v2 import answer, observation
from tests.fakes.tools import StubTool
from tests.infrastructure.models.test_empty_output_regeneration import (
    HIDDEN_TEXT,
    USAGE,
    reasoning_only,
)
from tests.infrastructure.models.test_json_argument_regeneration import _PayloadStream
from tests.infrastructure.models.test_openai_responses_protocol import (
    _assistant_message,
    _completed_response,
)

V2 = replace(OPTIONS, shopping_dialogue_v2_enabled=True, shopping_decision_version=2)


def _previous() -> Presentation:
    _, task = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={"use_case": "office"},
        preference_fields=("use_case",),
        run_id=RUN_ID,
    )
    return Presentation(blocks=(task,))


def _why() -> str:
    task = _previous().blocks[0]
    assert isinstance(task, TaskOutcomeBlock)
    reason = "上次选择键盘，是因为你的办公用途与它的桌面工作介绍相符。"
    return json.dumps(
        {
            "dialogue": _canonical_dialogue("explain_recommendation"),
            "outcome": "answer",
            "content": "上次选择键盘，是因为你的办公用途与它的桌面工作介绍相符。",
            "recommendations": [item.model_copy(update={'reason': reason}).model_dump(mode='json')
                                for item in task.data.recommendations],
        },
        ensure_ascii=False,
    )


def _search_call(intent: str = "recommend") -> ModelToolCall:
    return ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="search",
            name="search_products_filtered",
            arguments={"query": "键盘", "dialogue": _canonical_dialogue(intent,
                updates={"requested_count": 1} if intent == "recommend" else None)},
        ),
        usage=FIRST_USAGE,
    )


@pytest.mark.asyncio
async def test_real_protocol_empty_then_why_preserves_evidence_without_search() -> None:
    requests: list[dict[str, object]] = []
    final = {
        **_completed_response(_assistant_message({"type": "output_text", "text": _why()})),
        "usage": {
            "input_tokens": 23,
            "output_tokens": 11,
            "input_tokens_details": {"cached_tokens": 5},
        },
    }
    payloads = [to_mutable_json_object(reasoning_only()), final]

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, stream=_PayloadStream(json.dumps(payloads[len(requests) - 1]).encode())
        )

    search = Search()
    previous = _previous()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(
            client=client,
            options=OpenAIResponsesOptions(
                api_key=SecretStr("synthetic-key"),
                model="synthetic-test",
                max_output_tokens=100,
                max_response_bytes=4096,
            ),
        )
        result = await runtime(provider, search, runtime_options=V2).run(
            run_id=RUN_ID,
            user_message="为什么推荐这些？",
            tool_context=CONTEXT,
            task_mode="shopping",
            previous_recommendation=previous,
        )
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 2 and result.tool_calls == 0 and not search.calls
    assert result.usage == _expected_usage(USAGE, SECOND_USAGE)
    assert "办公用途" in result.answer and HIDDEN_TEXT not in result.answer
    assert result.presentation is not None
    assert all(block.kind != "product_search" for block in result.presentation.blocks)
    assert previous == _previous()
    assert len(requests) == 2 and all(request["tools"] for request in requests)
    instructions = str(requests[1]["instructions"])
    assert "empty" in instructions and "intent" in instructions and "JSON" in instructions
    assert "previous function arguments were invalid JSON" not in instructions
    assert HIDDEN_TEXT not in str(requests)


@pytest.mark.asyncio
async def test_readonly_v2_recovers_after_read_without_repeating_the_read() -> None:
    search = Search()
    provider = _SequenceProvider(
        _search_call(),
        _format_error(SECOND_USAGE),
        ModelAnswer(content='{"outcome":"unknown","content":"资料不足。"}', usage=FIRST_USAGE),
    )
    result = await _runtime(provider, search, options=V2).run(
        run_id=RUN_ID,
        user_message="推荐一款键盘",
        tool_context=CONTEXT,
        task_mode="shopping",
    )
    assert isinstance(result, AgentRunSuccess)
    assert len(provider.requests) == result.model_steps == 3
    assert result.tool_calls == len(search.calls) == 1
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE, FIRST_USAGE)
    assert provider.requests[2].messages[1:] == provider.requests[1].messages[1:]


@pytest.mark.asyncio
@pytest.mark.parametrize("later", [False, True])
async def test_second_empty_output_terminates_after_one_regeneration(later: bool) -> None:
    search = Search()
    prefix = [_search_call()] if later else []
    provider = _SequenceProvider(*prefix, _format_error(), _format_error(SECOND_USAGE))
    result = await _runtime(provider, search, options=V2).run(
        run_id=RUN_ID,
        user_message="推荐一款键盘" if later else "为什么推荐这些？",
        tool_context=CONTEXT,
        task_mode="shopping",
        previous_recommendation=_previous(),
    )
    # Without a validated first decision, historical text cannot authorize
    # replaying recommendations after two opaque provider failures.
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert len(provider.requests) == result.model_steps == 2 + int(later)
    assert result.tool_calls == len(search.calls) == int(later)
    assert result.usage == _expected_usage(
        *([FIRST_USAGE] if later else []), FIRST_USAGE, SECOND_USAGE
    )


@pytest.mark.asyncio
async def test_repeated_empty_without_semantics_cannot_infer_history_clarification() -> None:
    provider = _SequenceProvider(_format_error(), _format_error(SECOND_USAGE))
    search = Search()
    result = await _runtime(provider, search, options=V2).run(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        tool_context=CONTEXT,
        task_mode="shopping",
        previous_recommendation=Presentation(blocks=(), truncated=True),
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == len(provider.requests) == 2
    assert result.tool_calls == 0 and not search.calls
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ordinary_failure", "unknown_usage", "missing_history"])
async def test_why_fallback_does_not_mask_unobservable_errors_or_missing_history(case: str) -> None:
    error = (
        ModelProviderError(retryable=False, usage=SECOND_USAGE)
        if case == "ordinary_failure"
        else _format_error(None if case == "unknown_usage" else SECOND_USAGE)
    )
    provider = _SequenceProvider(_format_error(), error)
    result = await _runtime(provider, Search(), options=V2).run(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        tool_context=CONTEXT,
        task_mode="shopping",
        previous_recommendation=None if case == "missing_history" else _previous(),
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == len(provider.requests) == 2 and result.tool_calls == 0


@pytest.mark.asyncio
async def test_why_answer_repair_does_not_enable_empty_output_fallback() -> None:
    provider = _SequenceProvider(ModelAnswer(content=_why()), _format_error())
    result = await _runtime(provider, Search(), options=V2).run(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        tool_context=CONTEXT,
        task_mode="shopping",
        previous_recommendation=Presentation(blocks=(), truncated=True),
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == len(provider.requests) == 2 and result.tool_calls == 0


@pytest.mark.asyncio
async def test_unconfirmed_history_does_not_bypass_second_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _SequenceProvider(_format_error(), _format_error(SECOND_USAGE))

    async def authorize(_: ToolContext) -> bool:
        return len(provider.requests) < 2

    agent = _runtime(provider, Search(), options=V2)
    monkeypatch.setattr(agent._tool_executor, "task_access_allowed", authorize)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        tool_context=CONTEXT,
        task_mode="shopping",
        previous_recommendation=_previous(),
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert len(provider.requests) == result.model_steps == 2
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)


@pytest.mark.asyncio
@pytest.mark.parametrize("format_first", [False, True])
async def test_format_regeneration_and_final_answer_repair_share_one_budget(
    format_first: bool,
) -> None:
    bad_answer = ModelAnswer(content="invalid final JSON", usage=SECOND_USAGE)
    outcomes = (_format_error(), bad_answer) if format_first else (bad_answer, _format_error())
    provider = _SequenceProvider(_search_call(), *outcomes)
    result = await _runtime(provider, Search(), options=V2).run(
        run_id=RUN_ID,
        user_message="推荐一款键盘",
        tool_context=CONTEXT,
        task_mode="shopping",
    )
    assert len(provider.requests) == result.model_steps == 3
    assert result.tool_calls == 1
    assert isinstance(result, AgentRunSuccess if format_first else AgentRunFailure)
    assert result.usage == _expected_usage(
        FIRST_USAGE, *((FIRST_USAGE, SECOND_USAGE) if format_first else (SECOND_USAGE, FIRST_USAGE))
    )


@pytest.mark.asyncio
async def test_format_retry_cannot_start_another_why_tool_repair() -> None:
    provider = _SequenceProvider(_format_error(), _search_call("explain_recommendation"))
    search = Search()
    result = await _runtime(provider, search, options=V2).run(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        tool_context=CONTEXT,
        task_mode="shopping",
        previous_recommendation=_previous(),
    )
    assert isinstance(result, AgentRunSuccess)
    assert len(provider.requests) == result.model_steps == 2
    assert result.tool_calls == 0 and not search.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unknown_usage", "ordinary_failure", "write_task"])
async def test_recovery_does_not_widen_unobservable_legacy_or_write_turns(case: str) -> None:
    tool = StubTool("propose_cart_change") if case == "write_task" else Search()
    call = (
        ModelToolCall(
            request=ToolCallRequest(tool_call_id="write", name=tool.definition.name, arguments={}),
            usage=FIRST_USAGE,
        )
        if case == "write_task"
        else _search_call()
    )
    error = (
        ModelProviderError(retryable=False, usage=SECOND_USAGE)
        if case == "ordinary_failure"
        else _format_error(None if case == "unknown_usage" else SECOND_USAGE)
    )
    provider = _SequenceProvider(call, error)
    result = await _runtime(provider, tool, options=V2).run(
        run_id=RUN_ID,
        user_message="准备购物车提案" if case == "write_task" else "推荐一款键盘",
        tool_context=CONTEXT,
        task_mode="shopping",
        references=SessionReferences(selected_constraints={"use_case": "office"}),
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert len(provider.requests) == 2
    assert len(tool.calls) == 1


@pytest.mark.asyncio
async def test_v2_disabled_does_not_recover_a_later_response_before_any_tool() -> None:
    provider = _SequenceProvider(
        ModelAnswer(content="先查询商品。", usage=FIRST_USAGE), _format_error(SECOND_USAGE)
    )
    search = Search()
    result = await _runtime(provider, search, options=OPTIONS).run(
        run_id=RUN_ID,
        user_message="推荐一款键盘",
        tool_context=CONTEXT,
        task_mode="shopping",
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == len(provider.requests) == 2
    assert result.tool_calls == 0 and not search.calls
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)


@pytest.mark.asyncio
async def test_readonly_regeneration_rechecks_task_access_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks = 0

    async def authorize(_: ToolContext) -> bool:
        nonlocal checks
        checks += 1
        return len(provider.requests) < 2

    provider = _SequenceProvider(_search_call(), _format_error(SECOND_USAGE))
    search = Search()
    agent = _runtime(provider, search, options=V2)
    monkeypatch.setattr(agent._tool_executor, "task_access_allowed", authorize)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="推荐一款键盘",
        tool_context=CONTEXT,
        task_mode="shopping",
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "TASK_ACCESS_DENIED"
    assert len(provider.requests) == 2 and checks >= 3
    assert result.tool_calls == len(search.calls) == 1
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)


@pytest.mark.asyncio
async def test_later_recovery_still_obeys_model_step_budget() -> None:
    provider = _SequenceProvider(_search_call(), _format_error())
    result = await _runtime(provider, Search(), options=replace(V2, max_steps=2)).run(
        run_id=RUN_ID,
        user_message="推荐一款键盘",
        tool_context=CONTEXT,
        task_mode="shopping",
    )
    assert isinstance(result, AgentRunFailure) and result.error.code == "MODEL_PROVIDER_FAILED"
    assert len(provider.requests) == 2
