import asyncio
import logging
from collections.abc import Callable, Mapping
from fractions import Fraction
from time import perf_counter
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelAnswer,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ToolResultMessage,
)
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.preferences import ReasoningEffort
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import (
    AgentRunFailure,
    AgentRunSuccess,
    AgentRuntimeOptions,
)
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.modules.ordering.models import OrderStatus, OrderStatusView
from ecommerce_agent.modules.ordering.queries import OrderQueryService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_order_status import GetOrderStatusTool
from ecommerce_agent.tools.contracts import (
    ExecutableTool,
    JsonObject,
    JsonValue,
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolFailure,
    ToolSuccess,
    to_json_object,
)
from ecommerce_agent.tools.errors import ToolRejectedError
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.order_queries import FakeOrderQueryRepository, FakeOrderStatusRecord
from tests.fakes.tools import StubTool

RUN_ID = UUID("00000000-0000-0000-0000-000000000901")
TRACE_ID = UUID("00000000-0000-0000-0000-000000000801")
TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")
TOOL_CONTEXT = ToolContext(actor=ActorContext(TENANT_ID, CUSTOMER_ID))
CORRELATED_TOOL_CONTEXT = ToolContext(
    actor=ActorContext(TENANT_ID, CUSTOMER_ID),
    trace_id=TRACE_ID,
    run_id=RUN_ID,
)


def options(
    *,
    max_steps: int = 6,
    max_tool_calls: int = 4,
    run_timeout_seconds: float = 1.0,
    model_timeout_seconds: float = 0.5,
    max_answer_bytes: int = 4_096,
) -> AgentRuntimeOptions:
    return AgentRuntimeOptions(
        max_steps=max_steps,
        max_tool_calls=max_tool_calls,
        run_timeout_seconds=run_timeout_seconds,
        model_timeout_seconds=model_timeout_seconds,
        max_answer_bytes=max_answer_bytes,
        # Historical scripted wires predate the production protocol-2 contract.
        # New current-protocol tests override this adapter explicitly.
        shopping_decision_version=1,
    )


def runtime(
    provider: ModelProvider,
    *tools: ExecutableTool,
    runtime_options: AgentRuntimeOptions | None = None,
    tool_timeout_seconds: float = 0.5,
    clock: Callable[[], float] | None = None,
) -> AgentRuntime:
    executor = ToolExecutor(
        ToolRegistry(tools),
        ToolExecutorOptions(
            timeout_seconds=tool_timeout_seconds,
            max_result_bytes=4_096,
        ),
    )
    return AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder("Use only supplied tools."),
        tool_executor=executor,
        options=runtime_options or options(),
        clock=clock or perf_counter,
    )


def assert_failure(
    result: object,
    *,
    code: str,
    model_steps: int,
    tool_calls: int,
) -> AgentRunFailure:
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == code
    assert result.model_steps == model_steps
    assert result.tool_calls == tool_calls
    return result


def model_call(
    call_id: str,
    arguments: JsonObject | None = None,
) -> ModelToolCall:
    return ModelToolCall(
        request=ToolCallRequest(
            tool_call_id=call_id,
            name="get_order_status",
            arguments=arguments or {"order_no": "10086"},
        )
    )


class InvalidResponseProvider:
    async def generate(self, request: ModelRequest) -> object:
        return object()


class ProposalStubOutput(BaseModel):
    status: str = "pending"
    requires_explicit_confirmation: bool = True


class ProposalStubTool(StubTool):
    def __init__(self, name: str, *, fail: bool = False, status: str = "pending") -> None:
        super().__init__(name)
        self.fail = fail
        self.status = status

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        if self.fail:
            raise ToolRejectedError(code="PROPOSAL_REJECTED", message="Rejected.", retryable=False)
        return ProposalStubOutput(
            status=self.status,
            requires_explicit_confirmation=self.status == "pending",
        )


class WaitingProvider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return ModelAnswer(content="released")


class CancellationSuppressingProvider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            return ModelAnswer(content="cancelled but returned")
        return ModelAnswer(content="released")


class CancellationReplacingProvider:
    def __init__(self, replacement: str) -> None:
        self._replacement = replacement
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            if self._replacement == "provider":
                raise ModelProviderError(retryable=False) from None
            raise RuntimeError("sensitive replacement provider failure") from None
        return ModelAnswer(content="released")


class ExpectedFailingProvider:
    async def generate(self, request: ModelRequest) -> ModelResponse:
        raise ModelProviderError(retryable=True)


class UnexpectedFailingProvider:
    async def generate(self, request: ModelRequest) -> ModelResponse:
        raise RuntimeError("sensitive provider response body")


class InvalidRetryabilityProvider:
    async def generate(self, request: ModelRequest) -> ModelResponse:
        raise ModelProviderError(retryable=cast(bool, "not-a-bool"))


class ProviderOwnedTimeoutError:
    async def generate(self, request: ModelRequest) -> ModelResponse:
        raise TimeoutError("sensitive provider timeout")


class FailingContextBuilder(ContextBuilder):
    def build(
        self,
        state: AgentRunState,
        tools: tuple[ToolDefinition, ...],
    ) -> ModelRequest:
        raise RuntimeError("sensitive context")


class TimeoutFailingContextBuilder(ContextBuilder):
    def build(
        self,
        state: AgentRunState,
        tools: tuple[ToolDefinition, ...],
    ) -> ModelRequest:
        raise TimeoutError("sensitive context timeout")


class BlockingOutput(BaseModel):
    value: str


class CooperativeBlockingTool:
    def __init__(self) -> None:
        self.call_count = 0
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="blocking_tool",
            description="Block until cancelled by the Executor timeout.",
            input_schema=to_json_object(
                {"type": "object", "properties": {}, "additionalProperties": False}
            ),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        self.call_count += 1
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return BlockingOutput(value="released")


class CancellationSuppressingTool:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.call_count = 0

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="cancellation_suppressing_tool",
            description="Return after observing cancellation.",
            input_schema=to_json_object(
                {"type": "object", "properties": {}, "additionalProperties": False}
            ),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        self.call_count += 1
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            return BlockingOutput(value="cancelled but returned")
        return BlockingOutput(value="released")


class CancellationReplacingTool:
    def __init__(self, replacement: str) -> None:
        self._replacement = replacement
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.call_count = 0

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="cancellation_replacing_tool",
            description="Raise another exception after observing cancellation.",
            input_schema=to_json_object(
                {"type": "object", "properties": {}, "additionalProperties": False}
            ),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        self.call_count += 1
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            if self._replacement == "controlled":
                raise ToolRejectedError(
                    code="REPLACEMENT_REJECTION",
                    message="Replacement rejection.",
                ) from None
            raise RuntimeError("sensitive replacement tool failure") from None
        return BlockingOutput(value="released")


def observed_failure(provider: ScriptedModelProvider) -> ToolFailure:
    message = provider.requests[1].messages[-1]
    assert isinstance(message, ToolResultMessage)
    assert isinstance(message.result, ToolFailure)
    return message.result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name",
    [
        "propose_cart_change",
        "propose_catalog_change",
        "propose_image_task",
        "propose_order_dispatch",
    ],
)
async def test_pending_proposal_cannot_be_reported_as_executed(tool_name: str) -> None:
    tool = ProposalStubTool(tool_name)
    requested = {
        "propose_cart_change": "准备购物车提案",
        "propose_catalog_change": "准备商品修改提案",
        "propose_image_task": "生成商品主图提案",
        "propose_order_dispatch": "准备发货提案",
    }[tool_name]
    arguments: dict[str, JsonValue] = (
        {"operation": "update"} if tool_name == "propose_catalog_change" else {}
    )
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="proposal-1",
            name=tool_name,
            arguments=arguments,
        )
    )
    provider = ScriptedModelProvider((call, ModelAnswer(content="已经执行。商品已发货。")))

    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message=requested,
        tool_context=TOOL_CONTEXT,
    )

    assert isinstance(result, AgentRunSuccess)
    assert result.answer == "本次运行创建了提案。实际执行结果请以提案面板当前状态为准。"
    assert len(tool.calls) == 1
    assert tool.calls[0][0].actor == TOOL_CONTEXT.actor
    assert tool.calls[0][0].trace_id == TOOL_CONTEXT.trace_id
    assert tool.calls[0][0].run_id == TOOL_CONTEXT.run_id
    assert tool.calls[0][1] == arguments
    observation = provider.requests[1].messages[-1]
    assert isinstance(observation, ToolResultMessage)
    assert observation.result.status == "success"


@pytest.mark.asyncio
async def test_failed_proposal_cannot_be_reported_as_created_or_executed() -> None:
    tool = ProposalStubTool("propose_cart_change", fail=True)
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="proposal-1",
            name="propose_cart_change",
            arguments={},
        )
    )
    provider = ScriptedModelProvider((call, ModelAnswer(content="已经执行。购物车已更新。")))

    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="准备购物车提案",
        tool_context=TOOL_CONTEXT,
    )

    assert isinstance(result, AgentRunSuccess)
    assert result.answer == (
        "本次运行未取得提案创建结果。请查看关联提案和运行步骤。核对当前状态后再操作。"
    )
    observation = provider.requests[1].messages[-1]
    assert isinstance(observation, ToolResultMessage)
    assert isinstance(observation.result, ToolFailure)


@pytest.mark.asyncio
async def test_replayed_terminal_proposal_uses_current_status_reference() -> None:
    tool = ProposalStubTool("propose_cart_change", status="applied")
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="proposal-1",
                    name="propose_cart_change",
                    arguments={},
                )
            ),
            ModelAnswer(content="仍在等待确认。"),
        )
    )
    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="准备购物车提案",
        tool_context=TOOL_CONTEXT,
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.answer == "本次运行返回了提案结果。实际执行结果请以提案面板当前状态为准。"


@pytest.mark.asyncio
async def test_deterministic_proposal_answer_respects_answer_byte_limit() -> None:
    tool = ProposalStubTool("propose_cart_change")
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="proposal-1",
                    name="propose_cart_change",
                    arguments={},
                )
            ),
            ModelAnswer(content="ok"),
        )
    )
    result = await runtime(provider, tool, runtime_options=options(max_answer_bytes=2)).run(
        run_id=RUN_ID,
        user_message="继续操作",
        tool_context=TOOL_CONTEXT,
    )
    assert_failure(result, code="MODEL_ANSWER_TOO_LARGE", model_steps=2, tool_calls=1)


@pytest.mark.asyncio
async def test_direct_model_answer_returns_success_without_tool_call() -> None:
    provider = ScriptedModelProvider((ModelAnswer(content="Hello."),))

    result = await runtime(provider).run(
        run_id=RUN_ID,
        user_message="Hello",
        tool_context=TOOL_CONTEXT,
    )

    assert result == AgentRunSuccess(
        usage=RunUsage(model_calls=result.model_steps),
        run_id=RUN_ID,
        answer="Hello.",
        model_steps=1,
        tool_calls=0,
    )
    assert len(provider.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reasoning_effort", [None, "low", "medium", "high", "xhigh"])
async def test_tool_call_result_is_observed_before_final_answer(
    reasoning_effort: ReasoningEffort | None,
) -> None:
    tool = StubTool("get_order_status")
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="call_001",
            name="get_order_status",
            arguments={"order_no": "10086"},
        )
    )
    provider = ScriptedModelProvider((call, ModelAnswer(content="Order 10086 is processing.")))

    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="Where is order 10086?",
        tool_context=TOOL_CONTEXT,
        reasoning_effort=reasoning_effort,
    )

    assert result == AgentRunSuccess(
        usage=RunUsage(model_calls=result.model_steps),
        run_id=RUN_ID,
        answer="Order 10086 is processing.",
        model_steps=2,
        tool_calls=1,
    )
    assert tool.calls == [(TOOL_CONTEXT, {"order_no": "10086"})]
    second_request = provider.requests[1]
    assistant_call = second_request.messages[-2]
    observation = second_request.messages[-1]
    assert isinstance(assistant_call, AssistantToolCallMessage)
    assert isinstance(observation, ToolResultMessage)
    assert observation.result.tool_call_id == "call_001"
    assert all(request.reasoning_effort == reasoning_effort for request in provider.requests)


@pytest.mark.asyncio
async def test_two_model_calls_and_tool_execution_share_trusted_correlation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent")
    tool = StubTool("get_order_status")
    provider = ScriptedModelProvider(
        (
            model_call("raw-model-call-id"),
            ModelAnswer(content="Safe final answer."),
        )
    )
    times = iter((10.0, 10.1, 20.0, 20.25))

    result = await runtime(provider, tool, clock=lambda: next(times)).run(
        run_id=RUN_ID,
        user_message="private prompt must not be logged",
        tool_context=CORRELATED_TOOL_CONTEXT,
    )

    assert isinstance(result, AgentRunSuccess)
    model_records = [
        record for record in caplog.records if record.getMessage().startswith("model_call_")
    ]
    assert [record.getMessage() for record in model_records] == [
        "model_call_started",
        "model_call_completed",
        "model_call_started",
        "model_call_completed",
    ]
    assert [vars(record)["model_step"] for record in model_records] == [1, 1, 2, 2]
    assert [vars(record).get("duration_ms") for record in model_records] == [
        None,
        100.0,
        None,
        250.0,
    ]
    assert all(vars(record)["trace_id"] == TRACE_ID for record in model_records)
    assert all(vars(record)["run_id"] == RUN_ID for record in model_records)
    tool_records = [
        record for record in caplog.records if record.getMessage().startswith("tool_execution_")
    ]
    assert [record.getMessage() for record in tool_records] == [
        "tool_execution_started",
        "tool_execution_completed",
    ]
    assert all(vars(record)["model_step"] == 1 for record in tool_records)
    assert all(vars(record)["trace_id"] == TRACE_ID for record in tool_records)
    assert all(vars(record)["run_id"] == RUN_ID for record in tool_records)
    execution_ids = [vars(record)["tool_execution_id"] for record in tool_records]
    assert len(set(execution_ids)) == 1
    assert isinstance(execution_ids[0], UUID)
    assert all("tool_call_id" not in vars(record) for record in caplog.records)
    rendered_records = repr([vars(record) for record in caplog.records])
    assert "raw-model-call-id" not in rendered_records
    assert "private prompt must not be logged" not in rendered_records
    assert tool.calls == [(CORRELATED_TOOL_CONTEXT, {"order_no": "10086"})]
    provider_payloads = "".join(request.model_dump_json() for request in provider.requests)
    assert str(TRACE_ID) not in provider_payloads
    assert str(RUN_ID) not in provider_payloads
    assert "tool_execution_id" not in provider_payloads


@pytest.mark.asyncio
async def test_unknown_tool_failure_is_observed_before_final_answer() -> None:
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="call_unknown",
            name="unknown_tool",
            arguments={},
        )
    )
    provider = ScriptedModelProvider((call, ModelAnswer(content="That capability is unavailable.")))

    result = await runtime(provider).run(
        run_id=RUN_ID,
        user_message="Use an unavailable capability.",
        tool_context=TOOL_CONTEXT,
    )

    assert result == AgentRunSuccess(
        usage=RunUsage(model_calls=result.model_steps),
        run_id=RUN_ID,
        answer="That capability is unavailable.",
        model_steps=2,
        tool_calls=1,
    )
    observation = provider.requests[1].messages[-1]
    assert isinstance(observation, ToolResultMessage)
    assert isinstance(observation.result, ToolFailure)
    assert observation.result.error.code == "UNKNOWN_TOOL"
    assert len(provider.requests) == 2


@pytest.mark.asyncio
async def test_real_order_status_tool_uses_server_owned_actor_context() -> None:
    repository = FakeOrderQueryRepository(
        (
            FakeOrderStatusRecord(
                tenant_id=TENANT_ID,
                customer_id=CUSTOMER_ID,
                view=OrderStatusView(
                    order_no="10086",
                    status=OrderStatus.PROCESSING,
                    shipment=None,
                ),
            ),
        )
    )
    tool = GetOrderStatusTool(OrderQueryService(repository))
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_10086",
                    name="get_order_status",
                    arguments={"order_no": "10086"},
                )
            ),
            ModelAnswer(content="Order 10086 is processing."),
        )
    )

    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="Where is order 10086?",
        tool_context=TOOL_CONTEXT,
    )

    assert isinstance(result, AgentRunSuccess)
    assert result.answer == "Order 10086 is processing."
    assert repository.calls == [(TENANT_ID, CUSTOMER_ID, "10086")]


class ChangingOrderStatusRepository(FakeOrderQueryRepository):
    def __init__(self) -> None:
        super().__init__()
        self.statuses = [OrderStatus.PROCESSING, OrderStatus.SHIPPED]

    async def get_status_for_customer(
        self,
        tenant_id: UUID,
        customer_id: UUID,
        order_no: str,
        *,
        subject: str | None = None,
    ) -> OrderStatusView | None:
        self.calls.append((tenant_id, customer_id, order_no))
        if (tenant_id, customer_id, order_no) != (TENANT_ID, CUSTOMER_ID, "10086"):
            return None
        return OrderStatusView(order_no=order_no, status=self.statuses.pop(0), shipment=None)


@pytest.mark.asyncio
async def test_same_argument_read_rechecks_current_order_state() -> None:
    repository = ChangingOrderStatusRepository()
    provider = ScriptedModelProvider(
        (
            model_call("read_1"),
            model_call("read_2"),
            ModelAnswer(content="The latest status is shipped."),
        )
    )

    result = await runtime(provider, GetOrderStatusTool(OrderQueryService(repository))).run(
        run_id=RUN_ID, user_message="Recheck order 10086", tool_context=TOOL_CONTEXT
    )

    assert isinstance(result, AgentRunSuccess)
    assert result.tool_calls == 2
    assert repository.calls == [(TENANT_ID, CUSTOMER_ID, "10086")] * 2
    observations = tuple(
        message.result
        for message in provider.requests[2].messages
        if isinstance(message, ToolResultMessage)
    )
    observed_statuses: list[JsonValue] = []
    for observation in observations:
        assert isinstance(observation, ToolSuccess)
        assert isinstance(observation.output, Mapping)
        observed_statuses.append(observation.output["status"])
    assert observed_statuses == ["processing", "shipped"]


@pytest.mark.asyncio
async def test_read_only_tool_still_rejects_reused_call_id() -> None:
    repository = ChangingOrderStatusRepository()
    provider = ScriptedModelProvider((model_call("read_1"), model_call("read_1")))

    result = await runtime(provider, GetOrderStatusTool(OrderQueryService(repository))).run(
        run_id=RUN_ID, user_message="Recheck order 10086", tool_context=TOOL_CONTEXT
    )

    assert_failure(result, code="DUPLICATE_TOOL_CALL_ID", model_steps=2, tool_calls=1)
    assert repository.calls == [(TENANT_ID, CUSTOMER_ID, "10086")]


@pytest.mark.asyncio
async def test_same_argument_proposal_is_not_executed_twice() -> None:
    tool = ProposalStubTool("propose_cart_change")
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="proposal-1", name="propose_cart_change", arguments={}
                )
            ),
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="proposal-2", name="propose_cart_change", arguments={}
                )
            ),
        )
    )

    result = await runtime(provider, tool).run(
        run_id=RUN_ID, user_message="准备购物车提案", tool_context=TOOL_CONTEXT
    )

    assert_failure(result, code="DUPLICATE_TOOL_CALL", model_steps=2, tool_calls=1)
    assert len(tool.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limit_name", "expected_code"),
    [("max_tool_calls", "MAX_TOOL_CALLS_EXCEEDED"), ("max_steps", "MAX_STEPS_EXCEEDED")],
)
async def test_repeatable_read_remains_bounded(limit_name: str, expected_code: str) -> None:
    repository = ChangingOrderStatusRepository()
    provider = ScriptedModelProvider(
        (model_call("read_1"), model_call("read_2"), model_call("read_3"))
    )
    limits = {limit_name: 2}

    result = await runtime(
        provider,
        GetOrderStatusTool(OrderQueryService(repository)),
        runtime_options=options(**limits),
    ).run(run_id=RUN_ID, user_message="Keep checking", tool_context=TOOL_CONTEXT)

    assert_failure(
        result,
        code=expected_code,
        model_steps=2 if limit_name == "max_steps" else 3,
        tool_calls=2,
    )
    assert repository.calls == [(TENANT_ID, CUSTOMER_ID, "10086")] * 2


@pytest.mark.asyncio
async def test_max_steps_stops_before_an_extra_model_call() -> None:
    tool = StubTool("get_order_status")
    provider = ScriptedModelProvider((model_call("call_001"),))

    result = await runtime(
        provider,
        tool,
        runtime_options=options(max_steps=1),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert_failure(result, code="MAX_STEPS_EXCEEDED", model_steps=1, tool_calls=1)
    assert len(provider.requests) == 1
    assert len(tool.calls) == 1


@pytest.mark.asyncio
async def test_max_tool_calls_stops_before_execution() -> None:
    tool = StubTool("get_order_status")
    provider = ScriptedModelProvider((model_call("call_001"),))

    result = await runtime(
        provider,
        tool,
        runtime_options=options(max_tool_calls=0),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert_failure(
        result,
        code="MAX_TOOL_CALLS_EXCEEDED",
        model_steps=1,
        tool_calls=0,
    )
    assert tool.calls == []


@pytest.mark.asyncio
async def test_duplicate_tool_call_id_stops_before_second_execution() -> None:
    tool = StubTool("get_order_status")
    provider = ScriptedModelProvider(
        (
            model_call("call_same"),
            model_call("call_same", to_json_object({"order_no": "10087"})),
        )
    )

    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    assert_failure(
        result,
        code="DUPLICATE_TOOL_CALL_ID",
        model_steps=2,
        tool_calls=1,
    )
    assert len(tool.calls) == 1


@pytest.mark.asyncio
async def test_canonical_duplicate_stops_before_second_execution() -> None:
    tool = StubTool("get_order_status")
    first = model_call(
        "call_001",
        to_json_object({"filters": {"status": "open", "page": 1}, "order_no": "10086"}),
    )
    reordered = model_call(
        "call_002",
        to_json_object({"order_no": "10086", "filters": {"page": 1, "status": "open"}}),
    )
    provider = ScriptedModelProvider((first, reordered))

    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    assert_failure(
        result,
        code="DUPLICATE_TOOL_CALL",
        model_steps=2,
        tool_calls=1,
    )
    assert len(tool.calls) == 1


@pytest.mark.asyncio
async def test_duplicate_error_precedes_exhausted_tool_call_budget() -> None:
    tool = StubTool("get_order_status")
    provider = ScriptedModelProvider(
        (
            model_call("call_same"),
            model_call("call_same", to_json_object({"order_no": "10087"})),
        )
    )

    result = await runtime(
        provider,
        tool,
        runtime_options=options(max_tool_calls=1),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert_failure(
        result,
        code="DUPLICATE_TOOL_CALL_ID",
        model_steps=2,
        tool_calls=1,
    )
    assert len(tool.calls) == 1


@pytest.mark.asyncio
async def test_answer_at_exact_utf8_byte_limit_succeeds() -> None:
    answer = "订单🙂"
    provider = ScriptedModelProvider((ModelAnswer(content=answer),))

    result = await runtime(
        provider,
        runtime_options=options(max_answer_bytes=len(answer.encode("utf-8"))),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert isinstance(result, AgentRunSuccess)
    assert result.answer == answer


@pytest.mark.asyncio
async def test_answer_one_utf8_byte_over_limit_is_rejected() -> None:
    answer = "订单🙂"
    provider = ScriptedModelProvider((ModelAnswer(content=answer),))

    result = await runtime(
        provider,
        runtime_options=options(max_answer_bytes=len(answer.encode("utf-8")) - 1),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert_failure(
        result,
        code="MODEL_ANSWER_TOO_LARGE",
        model_steps=1,
        tool_calls=0,
    )


@pytest.mark.asyncio
async def test_invalid_normalized_model_response_is_safe() -> None:
    provider = cast(ModelProvider, InvalidResponseProvider())

    result = await runtime(provider).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="INVALID_MODEL_RESPONSE",
        model_steps=1,
        tool_calls=0,
    )
    assert "object" not in failure.model_dump_json()


@pytest.mark.asyncio
async def test_model_timeout_is_distinct_and_cancels_provider() -> None:
    provider = WaitingProvider()
    execution = runtime(
        provider,
        runtime_options=options(
            run_timeout_seconds=0.5,
            model_timeout_seconds=0.01,
        ),
    )

    result = await execution.run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="MODEL_TIMEOUT",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is True
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)


@pytest.mark.asyncio
async def test_run_timeout_is_authoritative_and_cancels_provider(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.agent.runtime.runtime")
    provider = WaitingProvider()
    times = iter((30.0, 30.25))
    execution = runtime(
        provider,
        runtime_options=options(
            run_timeout_seconds=0.01,
            model_timeout_seconds=0.5,
        ),
        clock=lambda: next(times),
    )

    result = await execution.run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=CORRELATED_TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="RUN_TIMEOUT",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is False
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)
    records = [record for record in caplog.records if record.getMessage().startswith("model_call_")]
    assert [record.getMessage() for record in records] == [
        "model_call_started",
        "model_call_cancelled",
    ]
    assert vars(records[-1])["duration_ms"] == 250.0
    assert "error_code" not in vars(records[-1])
    assert "error_type" not in vars(records[-1])
    assert "agent_runtime_failed" not in caplog.text


@pytest.mark.asyncio
async def test_external_cancellation_propagates_without_failure_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.agent.runtime.runtime")
    provider = WaitingProvider()
    times = iter((40.0, 40.5))
    execution = asyncio.create_task(
        runtime(provider, clock=lambda: next(times)).run(
            run_id=RUN_ID,
            user_message="message",
            tool_context=CORRELATED_TOOL_CONTEXT,
        )
    )
    await asyncio.wait_for(provider.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)
    assert "model_provider_failed" not in caplog.text
    assert "agent_runtime_failed" not in caplog.text
    records = [record for record in caplog.records if record.getMessage().startswith("model_call_")]
    assert [record.getMessage() for record in records] == [
        "model_call_started",
        "model_call_cancelled",
    ]
    terminal = vars(records[-1])
    assert terminal["trace_id"] == TRACE_ID
    assert terminal["run_id"] == RUN_ID
    assert terminal["model_step"] == 1
    assert terminal["duration_ms"] == 500.0
    assert "error_code" not in terminal
    assert "error_type" not in terminal


@pytest.mark.asyncio
async def test_swallowed_model_deadline_is_retryable_model_timeout() -> None:
    provider = CancellationSuppressingProvider()

    result = await runtime(
        provider,
        runtime_options=options(
            run_timeout_seconds=0.5,
            model_timeout_seconds=0.01,
        ),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    failure = assert_failure(
        result,
        code="MODEL_TIMEOUT",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is True
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)


@pytest.mark.asyncio
async def test_swallowed_run_deadline_during_provider_is_run_timeout() -> None:
    provider = CancellationSuppressingProvider()

    result = await runtime(
        provider,
        runtime_options=options(
            run_timeout_seconds=0.01,
            model_timeout_seconds=0.5,
        ),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    failure = assert_failure(result, code="RUN_TIMEOUT", model_steps=1, tool_calls=0)
    assert failure.error.retryable is False
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)


@pytest.mark.asyncio
async def test_swallowed_external_cancellation_during_provider_still_propagates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = CancellationSuppressingProvider()
    execution = asyncio.create_task(
        runtime(provider).run(
            run_id=RUN_ID,
            user_message="message",
            tool_context=CORRELATED_TOOL_CONTEXT,
        )
    )
    await asyncio.wait_for(provider.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)
    assert "model_provider_failed" not in caplog.text
    assert "agent_runtime_failed" not in caplog.text


@pytest.mark.parametrize("replacement", ("provider", "runtime"))
@pytest.mark.asyncio
async def test_replacement_exception_after_model_deadline_is_timeout_without_provider_log(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = CancellationReplacingProvider(replacement)

    result = await runtime(
        provider,
        runtime_options=options(
            run_timeout_seconds=0.5,
            model_timeout_seconds=0.01,
        ),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    failure = assert_failure(
        result,
        code="MODEL_TIMEOUT",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is True
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)
    assert "model_provider_failed" not in caplog.text


@pytest.mark.parametrize("replacement", ("provider", "runtime"))
@pytest.mark.asyncio
async def test_provider_exception_after_external_cancel_still_propagates_without_log(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = CancellationReplacingProvider(replacement)
    execution = asyncio.create_task(
        runtime(provider).run(
            run_id=RUN_ID,
            user_message="message",
            tool_context=TOOL_CONTEXT,
        )
    )
    await asyncio.wait_for(provider.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)
    assert "model_provider_failed" not in caplog.text
    assert "agent_runtime_failed" not in caplog.text


@pytest.mark.parametrize("replacement", ("provider", "runtime"))
@pytest.mark.asyncio
async def test_provider_exception_after_run_deadline_is_run_timeout_without_log(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = CancellationReplacingProvider(replacement)

    result = await runtime(
        provider,
        runtime_options=options(
            run_timeout_seconds=0.01,
            model_timeout_seconds=0.5,
        ),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert_failure(result, code="RUN_TIMEOUT", model_steps=1, tool_calls=0)
    await asyncio.wait_for(provider.cancelled.wait(), timeout=0.1)
    assert "model_provider_failed" not in caplog.text
    assert "agent_runtime_failed" not in caplog.text


@pytest.mark.asyncio
async def test_real_timeout_values_are_normalized_before_asyncio_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_timeout = asyncio.timeout
    received_delays: list[float] = []

    def timeout_requiring_float(delay: float | None) -> asyncio.Timeout:
        if delay is not None:
            assert type(delay) is float
            received_delays.append(delay)
        return original_timeout(delay)

    monkeypatch.setattr(asyncio, "timeout", timeout_requiring_float)
    provider = ScriptedModelProvider((ModelAnswer(content="Hello."),))

    result = await runtime(
        provider,
        runtime_options=options(
            run_timeout_seconds=cast(float, Fraction(1, 1)),
            model_timeout_seconds=cast(float, Fraction(1, 2)),
        ),
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert isinstance(result, AgentRunSuccess)
    assert received_delays == [1.0, 0.5]


@pytest.mark.parametrize(
    ("case", "expected_code", "expected_level", "expected_error_type"),
    (
        ("timeout", "MODEL_TIMEOUT", logging.WARNING, None),
        ("expected", "MODEL_PROVIDER_FAILED", logging.WARNING, None),
        ("unexpected", "MODEL_PROVIDER_FAILED", logging.ERROR, "RuntimeError"),
    ),
)
@pytest.mark.asyncio
async def test_model_failure_events_have_closed_safe_metadata(
    case: str,
    expected_code: str,
    expected_level: int,
    expected_error_type: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.agent.runtime.runtime")
    if case == "timeout":
        provider: ModelProvider = WaitingProvider()
        runtime_options = options(model_timeout_seconds=0.01)
    elif case == "expected":
        provider = ExpectedFailingProvider()
        runtime_options = options()
    else:
        provider = UnexpectedFailingProvider()
        runtime_options = options()
    times = iter((50.0, 50.125))

    result = await runtime(
        provider,
        runtime_options=runtime_options,
        clock=lambda: next(times),
    ).run(
        run_id=RUN_ID,
        user_message="private model prompt",
        tool_context=CORRELATED_TOOL_CONTEXT,
    )

    assert isinstance(result, AgentRunFailure)
    assert result.error.code == expected_code
    records = [record for record in caplog.records if record.getMessage().startswith("model_call_")]
    assert [record.getMessage() for record in records] == [
        "model_call_started",
        "model_call_failed",
    ]
    terminal = records[-1]
    fields = vars(terminal)
    assert terminal.levelno == expected_level
    assert fields["trace_id"] == TRACE_ID
    assert fields["run_id"] == RUN_ID
    assert fields["model_step"] == 1
    assert fields["duration_ms"] == 125.0
    assert fields["error_code"] == expected_code
    if expected_error_type is None:
        assert "error_type" not in fields
    else:
        assert fields["error_type"] == expected_error_type
    rendered = repr([vars(record) for record in records])
    assert "private model prompt" not in rendered
    assert "sensitive provider response body" not in rendered


@pytest.mark.asyncio
async def test_expected_provider_failure_preserves_only_retryability() -> None:
    result = await runtime(ExpectedFailingProvider()).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="MODEL_PROVIDER_FAILED",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is True


@pytest.mark.asyncio
async def test_unexpected_provider_failure_is_logged_without_sensitive_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.agent.runtime.runtime")

    result = await runtime(UnexpectedFailingProvider()).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="MODEL_PROVIDER_FAILED",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is False
    record = caplog.records[-1]
    assert record.getMessage() == "model_call_failed"
    assert vars(record)["run_id"] == RUN_ID
    assert vars(record)["model_step"] == 1
    assert vars(record)["error_code"] == "MODEL_PROVIDER_FAILED"
    assert vars(record)["error_type"] == "RuntimeError"
    assert record.exc_info is None
    assert "sensitive provider response body" not in failure.model_dump_json()
    assert "sensitive provider response body" not in caplog.text


@pytest.mark.asyncio
async def test_invalid_provider_retryability_is_sanitized_at_runtime_boundary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.agent.runtime.runtime")

    result = await runtime(InvalidRetryabilityProvider()).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="MODEL_PROVIDER_FAILED",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is False
    record = caplog.records[-1]
    assert record.getMessage() == "model_call_failed"
    assert vars(record)["error_code"] == "MODEL_PROVIDER_FAILED"
    assert vars(record)["error_type"] == "TypeError"
    assert record.exc_info is None
    assert "not-a-bool" not in failure.model_dump_json()
    assert "not-a-bool" not in caplog.text


@pytest.mark.asyncio
async def test_provider_owned_timeout_error_is_an_unexpected_provider_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.agent.runtime.runtime")

    result = await runtime(ProviderOwnedTimeoutError()).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="MODEL_PROVIDER_FAILED",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is False
    record = caplog.records[-1]
    assert record.getMessage() == "model_call_failed"
    assert vars(record)["run_id"] == RUN_ID
    assert vars(record)["model_step"] == 1
    assert vars(record)["error_type"] == "TimeoutError"
    assert record.exc_info is None
    assert "sensitive provider timeout" not in failure.model_dump_json()
    assert "sensitive provider timeout" not in caplog.text


@pytest.mark.asyncio
async def test_script_exhaustion_is_a_safe_non_retryable_provider_failure() -> None:
    result = await runtime(ScriptedModelProvider(())).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    failure = assert_failure(
        result,
        code="MODEL_PROVIDER_FAILED",
        model_steps=1,
        tool_calls=0,
    )
    assert failure.error.retryable is False
    assert "script" not in failure.model_dump_json().lower()


@pytest.mark.asyncio
async def test_unexpected_runtime_failure_is_safely_logged_and_reraised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.agent.runtime.runtime")
    provider = ScriptedModelProvider((ModelAnswer(content="unused"),))
    executor = ToolExecutor(
        ToolRegistry(),
        ToolExecutorOptions(timeout_seconds=0.5, max_result_bytes=4_096),
    )
    execution = AgentRuntime(
        model_provider=provider,
        context_builder=FailingContextBuilder("system"),
        tool_executor=executor,
        options=options(),
    )

    with pytest.raises(RuntimeError, match="sensitive context"):
        await execution.run(
            run_id=RUN_ID,
            user_message="message",
            tool_context=CORRELATED_TOOL_CONTEXT,
        )

    record = caplog.records[-1]
    assert record.getMessage() == "agent_runtime_failed"
    assert vars(record)["trace_id"] == TRACE_ID
    assert vars(record)["run_id"] == RUN_ID
    assert vars(record)["model_step"] == 0
    assert vars(record)["tool_calls"] == 0
    assert vars(record)["error_type"] == "RuntimeError"
    assert record.exc_info is None
    assert "sensitive context" not in caplog.text
    assert provider.requests == ()


@pytest.mark.asyncio
async def test_programmer_owned_timeout_error_is_safely_logged_and_reraised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.agent.runtime.runtime")
    executor = ToolExecutor(
        ToolRegistry(),
        ToolExecutorOptions(timeout_seconds=0.5, max_result_bytes=4_096),
    )
    execution = AgentRuntime(
        model_provider=ScriptedModelProvider((ModelAnswer(content="unused"),)),
        context_builder=TimeoutFailingContextBuilder("system"),
        tool_executor=executor,
        options=options(),
    )

    with pytest.raises(TimeoutError, match="sensitive context timeout"):
        await execution.run(
            run_id=RUN_ID,
            user_message="message",
            tool_context=TOOL_CONTEXT,
        )

    record = caplog.records[-1]
    assert record.getMessage() == "agent_runtime_failed"
    assert vars(record)["run_id"] == RUN_ID
    assert vars(record)["model_step"] == 0
    assert vars(record)["tool_calls"] == 0
    assert vars(record)["error_type"] == "TimeoutError"
    assert record.exc_info is None
    assert "sensitive context timeout" not in caplog.text


@pytest.mark.asyncio
async def test_invalid_tool_arguments_are_observed_without_retry() -> None:
    tool = GetOrderStatusTool(OrderQueryService(FakeOrderQueryRepository(())))
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_invalid",
                    name="get_order_status",
                    arguments={
                        "order_no": "10086",
                        "customer_id": "model-selected-identity",
                    },
                )
            ),
            ModelAnswer(content="The request arguments were invalid."),
        )
    )

    result = await runtime(provider, tool).run(
        run_id=RUN_ID,
        user_message="message",
        tool_context=TOOL_CONTEXT,
    )

    assert isinstance(result, AgentRunSuccess)
    assert observed_failure(provider).error.code == "INVALID_TOOL_ARGUMENTS"
    assert result.tool_calls == 1
    assert len(provider.requests) == 2


@pytest.mark.asyncio
async def test_tool_timeout_is_observed_without_retry() -> None:
    tool = CooperativeBlockingTool()
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_timeout",
                    name="blocking_tool",
                    arguments={},
                )
            ),
            ModelAnswer(content="The Tool timed out."),
        )
    )

    result = await runtime(
        provider,
        tool,
        tool_timeout_seconds=0.01,
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert isinstance(result, AgentRunSuccess)
    assert observed_failure(provider).error.code == "TOOL_TIMEOUT"
    assert tool.call_count == 1
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)


@pytest.mark.asyncio
async def test_run_timeout_during_tool_execution_is_authoritative() -> None:
    tool = CooperativeBlockingTool()
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_timeout",
                    name="blocking_tool",
                    arguments={},
                )
            ),
        )
    )

    result = await runtime(
        provider,
        tool,
        runtime_options=options(
            run_timeout_seconds=0.01,
            model_timeout_seconds=0.5,
        ),
        tool_timeout_seconds=0.5,
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert_failure(result, code="RUN_TIMEOUT", model_steps=1, tool_calls=1)
    assert tool.call_count == 1
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)


@pytest.mark.asyncio
async def test_swallowed_tool_deadline_is_one_timeout_observation_without_retry() -> None:
    tool = CancellationSuppressingTool()
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_tool_timeout",
                    name="cancellation_suppressing_tool",
                    arguments={},
                )
            ),
            ModelAnswer(content="The Tool timed out."),
        )
    )

    result = await runtime(
        provider,
        tool,
        tool_timeout_seconds=0.01,
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert isinstance(result, AgentRunSuccess)
    assert observed_failure(provider).error.code == "TOOL_TIMEOUT"
    assert tool.call_count == 1
    assert len(provider.requests) == 2
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)


@pytest.mark.asyncio
async def test_swallowed_external_cancellation_during_tool_still_propagates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tool = CancellationSuppressingTool()
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_cancelled_tool",
                    name="cancellation_suppressing_tool",
                    arguments={},
                )
            ),
        )
    )
    execution = asyncio.create_task(
        runtime(provider, tool).run(
            run_id=RUN_ID,
            user_message="message",
            tool_context=TOOL_CONTEXT,
        )
    )
    await asyncio.wait_for(tool.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    assert tool.call_count == 1
    assert "tool_execution_failed" not in caplog.text
    assert "agent_runtime_failed" not in caplog.text


@pytest.mark.asyncio
async def test_swallowed_run_deadline_during_tool_is_run_timeout() -> None:
    tool = CancellationSuppressingTool()
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_run_timeout",
                    name="cancellation_suppressing_tool",
                    arguments={},
                )
            ),
        )
    )

    result = await runtime(
        provider,
        tool,
        runtime_options=options(
            run_timeout_seconds=0.01,
            model_timeout_seconds=0.5,
        ),
        tool_timeout_seconds=0.5,
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    failure = assert_failure(result, code="RUN_TIMEOUT", model_steps=1, tool_calls=1)
    assert failure.error.retryable is False
    assert tool.call_count == 1
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)


@pytest.mark.parametrize("replacement", ("controlled", "runtime"))
@pytest.mark.asyncio
async def test_replacement_exception_after_tool_deadline_logs_safe_timeout(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tool = CancellationReplacingTool(replacement)
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_runtime_timeout",
                    name="cancellation_replacing_tool",
                    arguments={},
                )
            ),
            ModelAnswer(content="The Tool timed out."),
        )
    )

    result = await runtime(
        provider,
        tool,
        tool_timeout_seconds=0.01,
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert isinstance(result, AgentRunSuccess)
    assert observed_failure(provider).error.code == "TOOL_TIMEOUT"
    assert tool.call_count == 1
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    terminal_records = [
        record for record in caplog.records if record.getMessage() == "tool_execution_failed"
    ]
    assert len(terminal_records) == 1
    assert vars(terminal_records[0])["error_code"] == "TOOL_TIMEOUT"
    assert "error_type" not in vars(terminal_records[0])


@pytest.mark.parametrize("replacement", ("controlled", "runtime"))
@pytest.mark.asyncio
async def test_tool_exception_after_external_cancel_still_propagates_without_log(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tool = CancellationReplacingTool(replacement)
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_external_exception",
                    name="cancellation_replacing_tool",
                    arguments={},
                )
            ),
            ModelAnswer(content="unused"),
        )
    )
    execution = asyncio.create_task(
        runtime(provider, tool).run(
            run_id=RUN_ID,
            user_message="message",
            tool_context=TOOL_CONTEXT,
        )
    )
    await asyncio.wait_for(tool.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    assert tool.call_count == 1
    assert "tool_execution_failed" not in caplog.text
    assert "agent_runtime_failed" not in caplog.text


@pytest.mark.parametrize("replacement", ("controlled", "runtime"))
@pytest.mark.asyncio
async def test_tool_exception_after_run_deadline_is_run_timeout_without_tool_log(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tool = CancellationReplacingTool(replacement)
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="call_run_exception",
                    name="cancellation_replacing_tool",
                    arguments={},
                )
            ),
            ModelAnswer(content="unused"),
        )
    )

    result = await runtime(
        provider,
        tool,
        runtime_options=options(
            run_timeout_seconds=0.01,
            model_timeout_seconds=0.5,
        ),
        tool_timeout_seconds=0.5,
    ).run(run_id=RUN_ID, user_message="message", tool_context=TOOL_CONTEXT)

    assert_failure(result, code="RUN_TIMEOUT", model_steps=1, tool_calls=1)
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    assert "tool_execution_failed" not in caplog.text
    assert "agent_runtime_failed" not in caplog.text
