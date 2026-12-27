import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
)
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.preferences import ReasoningEffort
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.models.usage import ModelUsage, RunUsage
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import (
    AgentRunFailure,
    AgentRunSuccess,
    AgentRuntimeOptions,
)
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import JsonValue, ToolCallRequest, ToolContext
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool

RUN_ID = UUID("00000000-0000-0000-0000-000000000901")
CONTEXT = ToolContext(
    actor=ActorContext(
        UUID("00000000-0000-0000-0000-000000000001"),
        UUID("00000000-0000-0000-0000-000000000101"),
    )
)
FIRST_USAGE = ModelUsage(input_tokens=13, output_tokens=7, cached_input_tokens=4)
SECOND_USAGE = ModelUsage(input_tokens=23, output_tokens=11, cached_input_tokens=5)
OPTIONS = AgentRuntimeOptions(
    max_steps=6,
    max_tool_calls=4,
    run_timeout_seconds=1.0,
    model_timeout_seconds=0.5,
    max_answer_bytes=4096,
)


def _canonical_dialogue(intent: str, *, updates: dict[str, JsonValue] | None = None
                        ) -> dict[str, JsonValue]:
    """Current protocol for synthetic recovery wires; never adapt authentic PUBLIC bytes."""
    return {
        'decision_version': 2, 'intent': intent, 'updates': updates or {}, 'evidence': {},
        'evidence_source': 'current_user_message', 'revision_mode': None,
        'revision_reference': None, 'revision_target': None,
    }


class _SequenceProvider:
    def __init__(self, *outcomes: ModelResponse | ModelProviderError) -> None:
        self.outcomes = outcomes
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        outcome = self.outcomes[len(self.requests) - 1]
        if isinstance(outcome, ModelProviderError):
            raise outcome
        return outcome


def _format_error(usage: ModelUsage | None = FIRST_USAGE) -> ModelProviderError:
    return ModelProviderError(retryable=False, usage=usage, format_regenerable=True)


def _runtime(
    provider: _SequenceProvider,
    *tools: StubTool,
    options: AgentRuntimeOptions = OPTIONS,
    authorizer: Callable[[ToolContext], Awaitable[bool]] | None = None,
) -> AgentRuntime:
    return AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder("Use only supplied tools."),
        tool_executor=ToolExecutor(
            ToolRegistry(tools),
            ToolExecutorOptions(timeout_seconds=0.5, max_result_bytes=4096),
            task_authorizer=authorizer,
        ),
        options=options,
    )


def _expected_usage(*usages: ModelUsage) -> RunUsage:
    result = RunUsage()
    for usage in usages:
        result = result.attempt().report(usage)
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("reasoning_effort", [None, "low", "medium", "high", "xhigh"])
async def test_first_format_error_regenerates_once_and_accounts_both_calls(
    reasoning_effort: ReasoningEffort | None,
) -> None:
    provider = _SequenceProvider(
        _format_error(),
        ModelAnswer(content="已核实。", usage=SECOND_USAGE),
    )
    result = await _runtime(provider).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
        reasoning_effort=reasoning_effort,
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 2
    assert result.tool_calls == 0
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)
    assert len(provider.requests) == 2
    first, second = provider.requests
    assert isinstance(first.messages[0], SystemMessage)
    assert isinstance(second.messages[0], SystemMessage)
    assert "JSON" in second.messages[0].content
    assert second.messages[0].content.startswith(first.messages[0].content)
    assert second.messages[1:] == first.messages[1:]
    assert first.reasoning_effort == second.reasoning_effort == reasoning_effort


@pytest.mark.asyncio
async def test_two_format_errors_terminate_without_a_third_call() -> None:
    provider = _SequenceProvider(_format_error(), _format_error(SECOND_USAGE))
    result = await _runtime(provider).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == 2
    assert result.tool_calls == 0
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)
    assert len(provider.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ("unknown_usage", "ordinary_failure", "transport_retryable"))
async def test_unobservable_or_non_format_failures_do_not_regenerate(kind: str) -> None:
    error = (
        _format_error(None)
        if kind == "unknown_usage"
        else ModelProviderError(retryable=kind == "transport_retryable", usage=FIRST_USAGE)
    )
    provider = _SequenceProvider(error)
    result = await _runtime(provider).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == 1
    assert len(provider.requests) == 1
    expected = RunUsage(model_calls=1) if kind == "unknown_usage" else _expected_usage(FIRST_USAGE)
    assert result.usage == expected


@pytest.mark.asyncio
async def test_format_error_after_a_tool_has_executed_does_not_regenerate() -> None:
    tool = StubTool("get_order_status")
    provider = _SequenceProvider(
        ModelToolCall(
            request=ToolCallRequest(
                tool_call_id="call_001",
                name=tool.definition.name,
                arguments={},
            ),
            usage=FIRST_USAGE,
        ),
        _format_error(SECOND_USAGE),
    )
    result = await _runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == 2
    assert result.tool_calls == 1
    assert len(tool.calls) == 1
    assert len(provider.requests) == 2
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)


@pytest.mark.asyncio
async def test_no_remaining_model_step_does_not_regenerate() -> None:
    provider = _SequenceProvider(_format_error())
    result = await _runtime(provider, options=replace(OPTIONS, max_steps=1)).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "MODEL_PROVIDER_FAILED"
    assert result.model_steps == 1
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_regeneration_requires_a_second_input_and_output_reservation() -> None:
    request = ContextBuilder("Use only supplied tools.").build(
        AgentRunState(run_id=RUN_ID, user_message="查询。"),
        (),
    )
    budget = len(request.model_dump_json().encode("utf-8")) + OPTIONS.model_output_reserve
    provider = _SequenceProvider(_format_error())
    result = await _runtime(provider, options=replace(OPTIONS, max_reserved_tokens=budget)).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "MAX_STEPS_EXCEEDED"
    assert result.model_steps == 1
    assert len(provider.requests) == 1
    assert result.usage == _expected_usage(FIRST_USAGE)


@pytest.mark.asyncio
async def test_reported_failed_call_tokens_can_exhaust_the_budget() -> None:
    usage = ModelUsage(input_tokens=10_001, output_tokens=1)
    provider = _SequenceProvider(_format_error(usage))
    result = await _runtime(provider, options=replace(OPTIONS, max_reserved_tokens=10_000)).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "MAX_STEPS_EXCEEDED"
    assert len(provider.requests) == 1
    assert result.usage == _expected_usage(usage)


@pytest.mark.asyncio
async def test_permission_is_rechecked_before_regeneration() -> None:
    checks = 0

    async def authorize(_: ToolContext) -> bool:
        nonlocal checks
        checks += 1
        return checks == 1

    provider = _SequenceProvider(_format_error())
    result = await _runtime(provider, authorizer=authorize).run(
        run_id=RUN_ID,
        user_message="查询。",
        tool_context=CONTEXT,
        task_mode="merchant_ops",
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "TASK_ACCESS_DENIED"
    assert checks == 2
    assert len(provider.requests) == 1
    assert result.usage == _expected_usage(FIRST_USAGE)


@pytest.mark.asyncio
async def test_regeneration_keeps_the_original_run_deadline() -> None:
    class BlockingSecondProvider(_SequenceProvider):
        async def generate(self, request: ModelRequest) -> ModelResponse:
            if self.requests:
                self.requests.append(request)
                await asyncio.Event().wait()
                raise AssertionError("unreachable")
            return await super().generate(request)

    provider = BlockingSecondProvider(_format_error())
    result = await _runtime(
        provider,
        options=replace(
            OPTIONS,
            run_timeout_seconds=0.05,
            model_timeout_seconds=1.0,
        ),
    ).run(run_id=RUN_ID, user_message="查询。", tool_context=CONTEXT)
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "RUN_TIMEOUT"
    assert result.model_steps == 2
    assert len(provider.requests) == 2
    assert result.usage == _expected_usage(FIRST_USAGE).attempt()


def _truncated_error(usage: ModelUsage | None = FIRST_USAGE) -> ModelProviderError:
    return ModelProviderError(
        retryable=False, usage=usage, format_regenerable=True,
        format_regeneration_shopping_only=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,message,enabled", [
    (None, "查询", False), ("shopping", "查看商品", False),
    ("shopping", "把商品加入购物车", True), ("merchant_ops", "查看商品", True),
])
async def test_output_truncation_has_no_new_legacy_or_write_retry(
    mode: TaskMode | None, message: str, enabled: bool,
) -> None:
    async def authorize(_: ToolContext) -> bool:
        return True

    provider = _SequenceProvider(_truncated_error())
    result = await _runtime(provider, authorizer=authorize, options=replace(
        OPTIONS, shopping_dialogue_v2_enabled=enabled,
    )).run(
        run_id=RUN_ID, user_message=message, tool_context=CONTEXT, task_mode=mode,
    )
    assert isinstance(result, AgentRunFailure)
    assert result.model_steps == 1 and len(provider.requests) == 1


@pytest.mark.asyncio
async def test_v2_reasoning_truncation_regenerates_once_with_known_usage() -> None:
    provider = _SequenceProvider(_truncated_error(), ModelAnswer(content=json.dumps({
        'dialogue': _canonical_dialogue('product_detail'),
        'outcome': 'unknown', 'content': '请选择商品。',
    }, ensure_ascii=False), usage=SECOND_USAGE))
    result = await _runtime(provider, options=replace(
        OPTIONS, shopping_dialogue_v2_enabled=True,
    )).run(run_id=RUN_ID, user_message="查看商品", tool_context=CONTEXT, task_mode="shopping")
    assert isinstance(result, AgentRunSuccess) and result.model_steps == 2
    assert result.usage == _expected_usage(FIRST_USAGE, SECOND_USAGE)
    assert provider.requests[0].reasoning_effort == provider.requests[1].reasoning_effort


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["unknown_usage", "second_truncation", "metadata_spent"])
async def test_truncation_uses_same_single_observable_correction_budget(kind: str) -> None:
    outcomes = (
        [_truncated_error(None)] if kind == "unknown_usage" else
        [_truncated_error(), _truncated_error(SECOND_USAGE)] if kind == "second_truncation" else
        [ModelAnswer(content='{"outcome":"unknown","content":"缺少元数据"}'), _truncated_error()]
    )
    provider = _SequenceProvider(*outcomes)
    result = await _runtime(provider, options=replace(
        OPTIONS, shopping_dialogue_v2_enabled=True,
    )).run(run_id=RUN_ID, user_message="查看商品", tool_context=CONTEXT, task_mode="shopping")
    assert isinstance(result, AgentRunFailure)
    assert result.model_steps == len(outcomes) and result.tool_calls == 0
    assert len(provider.requests) == len(outcomes)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_is_tool", [True, False])
async def test_shopping_first_decision_repair_spells_out_protocol_and_logs_rejection(
    first_is_tool: bool, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="ecommerce_agent.agent.runtime.runtime")
    partial: dict[str, JsonValue] = {
        "intent": "product_detail", "updates": {}, "evidence": {}, "decision_version": 2,
    }
    rejected = ModelToolCall(request=ToolCallRequest(
        tool_call_id="unexecuted", name="get_product_detail", arguments={"dialogue": partial},
    )) if first_is_tool else ModelAnswer(content=json.dumps({
        "outcome": "unknown", "content": "confidential scratch", "dialogue": partial,
    }))
    complete = ModelAnswer(content=json.dumps({
        "dialogue": _canonical_dialogue("product_detail"),
        "outcome": "unknown", "content": "请选择商品。",
    }))
    provider = _SequenceProvider(rejected, complete)
    result = await _runtime(provider, options=replace(
        OPTIONS, shopping_dialogue_v2_enabled=True,
    )).run(run_id=RUN_ID, user_message="查看商品", tool_context=CONTEXT, task_mode="shopping")
    assert isinstance(result, AgentRunSuccess)
    assert result.model_steps == 2 and result.tool_calls == 0
    system = provider.requests[1].messages[0]
    assert isinstance(system, SystemMessage)
    correction = system.content.split("结构化语义决策缺失或无效", 1)[1]
    assert "dialogue:{intent,updates,evidence}" not in correction
    assert all(field in correction.split("具体校验错误", 1)[0] for field in (
        "decision_version", "revision_mode", "revision_reference", "revision_target",
    ))
    records = [record for record in caplog.records if record.msg == "shopping_metadata_rejected"]
    assert len(records) == 1
    assert getattr(records[0], "metadata_reason", None) == "missing_revision_fields"
    assert getattr(records[0], "response_kind", None) == ("tool" if first_is_tool else "answer")
    assert "confidential scratch" not in repr(vars(records[0]))
