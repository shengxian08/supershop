import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from fractions import Fraction
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from ecommerce_agent.modules.ordering.models import (
    OrderStatus,
    OrderStatusView,
    ShipmentEventView,
    ShipmentStatus,
    ShipmentView,
)
from ecommerce_agent.modules.ordering.queries import OrderQueryService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_order_status import GetOrderStatusTool
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolFailure,
    ToolSuccess,
    to_json_object,
)
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.order_queries import FakeOrderQueryRepository, FakeOrderStatusRecord
from tests.fakes.tools import StubTool

TENANT_A = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_A = UUID("00000000-0000-0000-0000-000000000101")
TRACE_ID = UUID("00000000-0000-0000-0000-000000000801")
RUN_ID = UUID("00000000-0000-0000-0000-000000000901")
TOOL_EXECUTION_ID = UUID("00000000-0000-0000-0000-000000000a01")
CONTEXT = ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A))
CORRELATED_CONTEXT = ToolContext(
    actor=ActorContext(TENANT_A, CUSTOMER_A),
    trace_id=TRACE_ID,
    run_id=RUN_ID,
)
UNICODE_VALUE = "订单🙂"
UNICODE_OUTPUT: dict[str, JsonValue] = {"value": UNICODE_VALUE}
UNICODE_RESULT_BYTES = len(
    json.dumps(
        UNICODE_OUTPUT,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
)


class GuardOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str


class UnserializableOutput(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        arbitrary_types_allowed=True,
    )

    value: object


class NumericOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: float


class EmptyArguments(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SensitiveArguments(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str

    @field_validator("value")
    @classmethod
    def reject_with_sensitive_message(cls, value: str) -> str:
        raise ValueError(f"rejected sensitive value: {value}")


class BlockingTool:
    def __init__(self) -> None:
        self.call_count = 0
        self.release = asyncio.Event()

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="blocking_tool",
            description="A test tool that blocks until cancelled.",
            input_schema=to_json_object({"type": "object", "properties": {}}),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        self.call_count += 1
        await self.release.wait()
        return GuardOutput(value="late")


class CooperativeBlockingTool:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.call_count = 0

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="cooperative_blocking_tool",
            description="A test tool that exposes cooperative cancellation.",
            input_schema=to_json_object({"type": "object", "properties": {}}),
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
            raise
        return GuardOutput(value="released")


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
            input_schema=to_json_object({"type": "object", "properties": {}}),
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
            return GuardOutput(value="cancelled but returned")
        return GuardOutput(value="released")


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
            input_schema=to_json_object({"type": "object", "properties": {}}),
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
            if self._replacement == "arguments":
                try:
                    EmptyArguments.model_validate({"unexpected": "value"})
                except ValidationError as error:
                    raise ToolArgumentValidationError(error) from None
            raise RuntimeError("sensitive replacement tool failure") from None
        return GuardOutput(value="released")


class FailingTool:
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="failing_tool",
            description="A test tool that raises an unexpected exception.",
            input_schema=to_json_object({"type": "object", "properties": {}}),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        raise RuntimeError("sensitive database detail")


class LargeResultTool:
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="large_result_tool",
            description="A test tool that returns a large result.",
            input_schema=to_json_object({"type": "object", "properties": {}}),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        return GuardOutput(value="x" * 1_000)


class UnicodeResultTool:
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="unicode_result_tool",
            description="A test tool that returns a multibyte Unicode result.",
            input_schema=to_json_object({"type": "object", "properties": {}}),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        return GuardOutput(value=UNICODE_VALUE)


class UnserializableTool:
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="unserializable_tool",
            description="A test tool that returns an unserializable value.",
            input_schema=to_json_object({"type": "object", "properties": {}}),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        return UnserializableOutput(value=object())


class NonFiniteResultTool:
    def __init__(self, value: float) -> None:
        self._value = value

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="non_finite_result_tool",
            description="A test tool that returns a non-finite number.",
            input_schema=to_json_object({"type": "object", "properties": {}}),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        return NumericOutput(value=self._value)


class SensitiveValidatorTool:
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="sensitive_validator_tool",
            description="A test tool with a sensitive custom validator.",
            input_schema=to_json_object(SensitiveArguments.model_json_schema()),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        try:
            SensitiveArguments.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        return GuardOutput(value="unreachable")


class OutputValidationFailureTool:
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="output_validation_failure_tool",
            description="A test tool whose output model validation fails.",
            input_schema=to_json_object(EmptyArguments.model_json_schema()),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        try:
            EmptyArguments.model_validate(arguments)
        except ValidationError as error:
            raise ToolArgumentValidationError(error) from None
        return NumericOutput.model_validate({"value": "invalid-output-value"})


def build_order_status_tool(*views: OrderStatusView) -> GetOrderStatusTool:
    repository = FakeOrderQueryRepository(
        FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, view) for view in views
    )
    return GetOrderStatusTool(OrderQueryService(repository))


def test_executor_exposes_its_registry_definition_snapshot() -> None:
    registry = ToolRegistry(
        [
            StubTool("search_products"),
            StubTool("get_order_status"),
        ]
    )
    executor = ToolExecutor(
        registry,
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )
    definitions_before = registry.definitions()

    definitions = executor.definitions()

    assert definitions == definitions_before
    assert [definition.name for definition in definitions] == [
        "get_order_status",
        "search_products",
    ]
    assert isinstance(definitions, tuple)
    with pytest.raises(TypeError):
        cast(list[ToolDefinition], definitions)[0] = definitions[0]
    assert registry.definitions() == definitions_before


@pytest.mark.asyncio
async def test_success_preserves_call_id_and_returns_json_output() -> None:
    view = OrderStatusView(
        order_no="10086",
        status=OrderStatus.PROCESSING,
        shipment=None,
    )
    executor = ToolExecutor(
        ToolRegistry([build_order_status_tool(view)]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_001",
            name="get_order_status",
            arguments={"order_no": "10086"},
        ),
        CONTEXT,
    )

    assert result == ToolSuccess(
        tool_call_id="call_001",
        tool_name="get_order_status",
        output={
            "order_no": "10086",
            "status": "processing",
            "shipment": None,
        },
    )


@pytest.mark.asyncio
async def test_success_events_use_server_execution_id_without_raw_call_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.tools.executor")
    raw_call_id = "model-owned-call-id-must-not-reach-record"
    argument_secret = "argument-secret-must-not-reach-record"
    times = iter((10.0, 10.125))
    executor = ToolExecutor(
        ToolRegistry([StubTool("safe_tool")]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
        tool_execution_id_factory=lambda: TOOL_EXECUTION_ID,
        clock=lambda: next(times),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id=raw_call_id,
            name="safe_tool",
            arguments={"secret": argument_secret},
        ),
        CORRELATED_CONTEXT,
        model_step=2,
    )

    assert isinstance(result, ToolSuccess)
    assert result.tool_call_id == raw_call_id
    records = [record for record in caplog.records if record.name.endswith("tools.executor")]
    assert [record.getMessage() for record in records] == [
        "tool_execution_started",
        "tool_execution_completed",
    ]
    for record in records:
        fields = vars(record)
        assert fields["trace_id"] == TRACE_ID
        assert fields["run_id"] == RUN_ID
        assert fields["model_step"] == 2
        assert fields["tool_execution_id"] == TOOL_EXECUTION_ID
        assert fields["tool_name"] == "safe_tool"
        assert "tool_call_id" not in fields
        rendered = repr(fields)
        assert raw_call_id not in rendered
        assert argument_secret not in rendered
    assert vars(records[-1])["duration_ms"] == 125.0


@pytest.mark.asyncio
async def test_two_executions_receive_distinct_server_execution_ids(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.tools.executor")
    execution_ids = iter(
        (
            UUID("00000000-0000-0000-0000-000000000a01"),
            UUID("00000000-0000-0000-0000-000000000a02"),
        )
    )
    times = iter((1.0, 1.0, 2.0, 2.0))
    executor = ToolExecutor(
        ToolRegistry([StubTool("safe_tool")]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
        tool_execution_id_factory=lambda: next(execution_ids),
        clock=lambda: next(times),
    )

    for call_id in ("call-one", "call-two"):
        await executor.execute(
            ToolCallRequest(tool_call_id=call_id, name="safe_tool", arguments={}),
            CORRELATED_CONTEXT,
        )

    started = [
        record
        for record in caplog.records
        if record.getMessage() == "tool_execution_started"
    ]
    assert [vars(record)["tool_execution_id"] for record in started] == [
        UUID("00000000-0000-0000-0000-000000000a01"),
        UUID("00000000-0000-0000-0000-000000000a02"),
    ]


@pytest.mark.asyncio
async def test_invalid_server_execution_id_is_rejected_before_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    executor = ToolExecutor(
        ToolRegistry([StubTool("safe_tool")]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
        tool_execution_id_factory=lambda: cast(UUID, "model-controlled-id"),
    )

    with pytest.raises(
        TypeError,
        match=r"^tool_execution_id_factory must return a UUID$",
    ):
        await executor.execute(
            ToolCallRequest(
                tool_call_id="private-call-id",
                name="safe_tool",
                arguments={},
            ),
            CORRELATED_CONTEXT,
        )

    assert not caplog.records


@pytest.mark.parametrize(
    ("case", "expected_code", "expected_level", "expected_error_type"),
    (
        ("unknown", "UNKNOWN_TOOL", logging.WARNING, None),
        ("invalid_arguments", "INVALID_TOOL_ARGUMENTS", logging.WARNING, None),
        ("rejected", "TOOL_REJECTED", logging.WARNING, None),
        ("timeout", "TOOL_TIMEOUT", logging.WARNING, None),
        ("oversized", "TOOL_RESULT_TOO_LARGE", logging.WARNING, None),
        ("unexpected", "TOOL_EXECUTION_FAILED", logging.ERROR, "RuntimeError"),
        ("output_validation", "TOOL_EXECUTION_FAILED", logging.ERROR, "ValidationError"),
        ("serialization", "TOOL_EXECUTION_FAILED", logging.ERROR, None),
    ),
)
@pytest.mark.asyncio
async def test_every_tool_failure_exit_emits_one_safe_terminal_event(
    case: str,
    expected_code: str,
    expected_level: int,
    expected_error_type: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.tools.executor")
    timeout_seconds = 0.01 if case == "timeout" else 1.0
    max_result_bytes = 32 if case == "oversized" else 4_096
    if case == "unknown":
        registry = ToolRegistry()
        name = "model_owned_unknown_tool"
        arguments: dict[str, JsonValue] = {}
    elif case == "invalid_arguments":
        registry = ToolRegistry([build_order_status_tool()])
        name = "get_order_status"
        arguments = {"order_no": "10086", "customer_id": "argument-secret"}
    elif case == "rejected":
        registry = ToolRegistry([build_order_status_tool()])
        name = "get_order_status"
        arguments = {"order_no": "10086"}
    elif case == "timeout":
        registry = ToolRegistry([BlockingTool()])
        name = "blocking_tool"
        arguments = {}
    elif case == "oversized":
        registry = ToolRegistry([LargeResultTool()])
        name = "large_result_tool"
        arguments = {}
    elif case == "unexpected":
        registry = ToolRegistry([FailingTool()])
        name = "failing_tool"
        arguments = {}
    elif case == "output_validation":
        registry = ToolRegistry([OutputValidationFailureTool()])
        name = "output_validation_failure_tool"
        arguments = {}
    else:
        registry = ToolRegistry([UnserializableTool()])
        name = "unserializable_tool"
        arguments = {}
    times = iter((20.0, 20.25))
    executor = ToolExecutor(
        registry,
        ToolExecutorOptions(
            timeout_seconds=timeout_seconds,
            max_result_bytes=max_result_bytes,
        ),
        tool_execution_id_factory=lambda: TOOL_EXECUTION_ID,
        clock=lambda: next(times),
    )
    raw_call_id = f"raw-{case}-call-id"

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id=raw_call_id,
            name=name,
            arguments=arguments,
        ),
        CORRELATED_CONTEXT,
        model_step=3,
    )

    assert isinstance(result, ToolFailure)
    assert result.tool_call_id == raw_call_id
    expected_result_code = "ORDER_NOT_FOUND" if case == "rejected" else expected_code
    assert result.error.code == expected_result_code
    records = [record for record in caplog.records if record.name.endswith("tools.executor")]
    assert [record.getMessage() for record in records] == [
        "tool_execution_started",
        "tool_execution_failed",
    ]
    terminal = records[-1]
    fields = vars(terminal)
    assert terminal.levelno == expected_level
    assert fields["error_code"] == expected_code
    assert fields["duration_ms"] == 250.0
    assert fields["tool_execution_id"] == TOOL_EXECUTION_ID
    assert "tool_call_id" not in fields
    if case == "unknown":
        assert all("tool_name" not in vars(record) for record in records)
        assert name not in repr([vars(record) for record in records])
    else:
        assert all(vars(record)["tool_name"] == name for record in records)
    if expected_error_type is None:
        if case == "serialization":
            assert isinstance(fields.get("error_type"), str)
        else:
            assert "error_type" not in fields
    else:
        assert fields["error_type"] == expected_error_type
    rendered = repr([vars(record) for record in records])
    assert raw_call_id not in rendered
    assert "argument-secret" not in rendered
    assert "sensitive database detail" not in rendered


@pytest.mark.asyncio
async def test_shipped_order_preserves_timezone_bearing_strings_in_json_output() -> None:
    view = OrderStatusView(
        order_no="10088",
        status=OrderStatus.SHIPPED,
        shipment=ShipmentView(
            carrier="SF Express",
            tracking_number="SF1234567890",
            status=ShipmentStatus.IN_TRANSIT,
            latest_event=ShipmentEventView(
                description="Arrived at Shanghai distribution center",
                occurred_at=datetime(2026, 8, 31, 2, 30, tzinfo=UTC),
                location="Shanghai",
            ),
            estimated_delivery_at=datetime(2026, 9, 1, 10, 0, tzinfo=UTC),
        ),
    )
    executor = ToolExecutor(
        ToolRegistry([build_order_status_tool(view)]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_shipped",
            name="get_order_status",
            arguments={"order_no": "10088"},
        ),
        CONTEXT,
    )

    assert result == ToolSuccess(
        tool_call_id="call_shipped",
        tool_name="get_order_status",
        output={
            "order_no": "10088",
            "status": "shipped",
            "shipment": {
                "carrier": "SF Express",
                "tracking_number": "SF1234567890",
                "status": "in_transit",
                "latest_event": {
                    "description": "Arrived at Shanghai distribution center",
                    "occurred_at": "2026-08-31T02:30:00Z",
                    "location": "Shanghai",
                },
                "estimated_delivery_at": "2026-09-01T10:00:00Z",
            },
        },
    )


@pytest.mark.asyncio
async def test_unknown_tool_returns_safe_failure() -> None:
    executor = ToolExecutor(
        ToolRegistry(),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_unknown",
            name="unregistered_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.tool_call_id == "call_unknown"
    assert result.tool_name == "unregistered_tool"
    assert result.error.code == "UNKNOWN_TOOL"
    assert result.error.message == "Requested tool is not available."
    assert result.error.retryable is False


@pytest.mark.asyncio
async def test_invalid_arguments_are_sanitized_without_raw_input() -> None:
    sensitive_value = "attacker-selected-customer"
    executor = ToolExecutor(
        ToolRegistry([build_order_status_tool()]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_invalid",
            name="get_order_status",
            arguments={
                "order_no": "10086",
                "customer_id": sensitive_value,
            },
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "INVALID_TOOL_ARGUMENTS"
    assert result.error.message == "Tool arguments are invalid."
    assert result.error.issues
    assert sensitive_value not in result.model_dump_json()


@pytest.mark.asyncio
async def test_custom_validator_message_is_replaced_with_fixed_safe_text() -> None:
    sensitive_value = "secret-from-rejected-input"
    executor = ToolExecutor(
        ToolRegistry([SensitiveValidatorTool()]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_sensitive_validator",
            name="sensitive_validator_tool",
            arguments={"value": sensitive_value},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "INVALID_TOOL_ARGUMENTS"
    assert result.error.issues
    assert {issue.message for issue in result.error.issues} == {"Invalid value."}
    assert sensitive_value not in result.model_dump_json()


@pytest.mark.asyncio
async def test_output_model_validation_failure_is_not_blamed_as_invalid_arguments() -> None:
    executor = ToolExecutor(
        ToolRegistry([OutputValidationFailureTool()]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_invalid_output",
            name="output_validation_failure_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_EXECUTION_FAILED"
    assert result.error.message == "Tool execution failed."
    assert result.error.issues == ()
    assert "invalid-output-value" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_controlled_tool_rejection_becomes_public_failure() -> None:
    executor = ToolExecutor(
        ToolRegistry([build_order_status_tool()]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_missing",
            name="get_order_status",
            arguments={"order_no": "10086"},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "ORDER_NOT_FOUND"
    assert result.error.message == "Order was not found."
    assert result.error.retryable is False


@pytest.mark.asyncio
async def test_timeout_is_safe_and_is_not_automatically_retryable() -> None:
    tool = BlockingTool()
    executor = ToolExecutor(
        ToolRegistry([tool]),
        ToolExecutorOptions(timeout_seconds=0.01, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_timeout",
            name="blocking_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_TIMEOUT"
    assert result.error.message == "Tool execution timed out."
    assert result.error.retryable is False
    assert tool.call_count == 1


@pytest.mark.asyncio
async def test_external_cancellation_propagates_without_failure_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.tools.executor")
    tool = CooperativeBlockingTool()
    executor = ToolExecutor(
        ToolRegistry([tool]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
        tool_execution_id_factory=lambda: TOOL_EXECUTION_ID,
        clock=iter((30.0, 30.5)).__next__,
    )
    execution = asyncio.create_task(
        executor.execute(
            ToolCallRequest(
                tool_call_id="call_cancelled",
                name="cooperative_blocking_tool",
                arguments={},
            ),
            CORRELATED_CONTEXT,
            model_step=4,
        )
    )
    await asyncio.wait_for(tool.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    assert tool.call_count == 1
    records = [record for record in caplog.records if record.name.endswith("tools.executor")]
    assert [record.getMessage() for record in records] == [
        "tool_execution_started",
        "tool_execution_cancelled",
    ]
    terminal = vars(records[-1])
    assert terminal["trace_id"] == TRACE_ID
    assert terminal["run_id"] == RUN_ID
    assert terminal["model_step"] == 4
    assert terminal["tool_execution_id"] == TOOL_EXECUTION_ID
    assert terminal["duration_ms"] == 500.0
    assert "error_code" not in terminal
    assert "error_type" not in terminal


@pytest.mark.asyncio
async def test_swallowed_tool_deadline_returns_timeout_without_retry() -> None:
    tool = CancellationSuppressingTool()
    executor = ToolExecutor(
        ToolRegistry([tool]),
        ToolExecutorOptions(timeout_seconds=0.01, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_swallowed_timeout",
            name="cancellation_suppressing_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_TIMEOUT"
    assert result.error.retryable is False
    assert tool.call_count == 1
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)


@pytest.mark.asyncio
async def test_swallowed_external_tool_cancellation_still_propagates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.tools.executor")
    tool = CancellationSuppressingTool()
    executor = ToolExecutor(
        ToolRegistry([tool]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )
    execution = asyncio.create_task(
        executor.execute(
            ToolCallRequest(
                tool_call_id="call_swallowed_cancel",
                name="cancellation_suppressing_tool",
                arguments={},
            ),
            CONTEXT,
        )
    )
    await asyncio.wait_for(tool.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    assert tool.call_count == 1
    assert all(
        record.getMessage() != "tool_execution_failed" for record in caplog.records
    )


@pytest.mark.parametrize("replacement", ("controlled", "arguments", "runtime"))
@pytest.mark.asyncio
async def test_replacement_exception_after_tool_deadline_is_timeout_without_log(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.tools.executor")
    tool = CancellationReplacingTool(replacement)
    executor = ToolExecutor(
        ToolRegistry([tool]),
        ToolExecutorOptions(timeout_seconds=0.01, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_runtime_after_timeout",
            name="cancellation_replacing_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_TIMEOUT"
    assert tool.call_count == 1
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    assert all(
        record.getMessage() != "tool_execution_failed" for record in caplog.records
    )


@pytest.mark.parametrize("replacement", ("controlled", "arguments", "runtime"))
@pytest.mark.asyncio
async def test_replacement_exception_after_external_cancel_still_propagates(
    replacement: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="ecommerce_agent.tools.executor")
    tool = CancellationReplacingTool(replacement)
    executor = ToolExecutor(
        ToolRegistry([tool]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )
    execution = asyncio.create_task(
        executor.execute(
            ToolCallRequest(
                tool_call_id=f"call_external_{replacement}",
                name="cancellation_replacing_tool",
                arguments={},
            ),
            CONTEXT,
        )
    )
    await asyncio.wait_for(tool.started.wait(), timeout=0.1)

    execution.cancel()

    with pytest.raises(asyncio.CancelledError):
        await execution
    await asyncio.wait_for(tool.cancelled.wait(), timeout=0.1)
    assert tool.call_count == 1
    assert all(
        record.getMessage() != "tool_execution_failed" for record in caplog.records
    )


@pytest.mark.asyncio
async def test_unexpected_failure_is_logged_by_type_and_sanitized(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ecommerce_agent.tools.executor")
    registry = ToolRegistry([FailingTool()])
    definitions_before = registry.definitions()
    executor = ToolExecutor(
        registry,
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_failed",
            name="failing_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_EXECUTION_FAILED"
    assert result.error.message == "Tool execution failed."
    record = caplog.records[-1]
    assert record.getMessage() == "tool_execution_failed"
    assert getattr(record, "tool_name") == "failing_tool"  # noqa: B009
    assert not hasattr(record, "tool_call_id")
    assert isinstance(getattr(record, "tool_execution_id"), UUID)  # noqa: B009
    assert getattr(record, "error_code") == "TOOL_EXECUTION_FAILED"  # noqa: B009
    assert getattr(record, "error_type") == "RuntimeError"  # noqa: B009
    assert record.exc_info is None
    assert "sensitive database detail" not in caplog.text
    assert registry.definitions() == definitions_before


@pytest.mark.asyncio
async def test_oversized_serialized_result_is_rejected() -> None:
    executor = ToolExecutor(
        ToolRegistry([LargeResultTool()]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=32),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_large",
            name="large_result_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_RESULT_TOO_LARGE"
    assert result.error.message == "Tool result exceeded the allowed size."


@pytest.mark.asyncio
async def test_multibyte_result_at_exact_utf8_byte_limit_succeeds() -> None:
    executor = ToolExecutor(
        ToolRegistry([UnicodeResultTool()]),
        ToolExecutorOptions(
            timeout_seconds=1.0,
            max_result_bytes=UNICODE_RESULT_BYTES,
        ),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_unicode_exact",
            name="unicode_result_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert result == ToolSuccess(
        tool_call_id="call_unicode_exact",
        tool_name="unicode_result_tool",
        output=UNICODE_OUTPUT,
    )


@pytest.mark.asyncio
async def test_multibyte_result_one_byte_over_utf8_limit_is_rejected() -> None:
    executor = ToolExecutor(
        ToolRegistry([UnicodeResultTool()]),
        ToolExecutorOptions(
            timeout_seconds=1.0,
            max_result_bytes=UNICODE_RESULT_BYTES - 1,
        ),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_unicode_large",
            name="unicode_result_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.tool_call_id == "call_unicode_large"
    assert result.tool_name == "unicode_result_tool"
    assert result.error.code == "TOOL_RESULT_TOO_LARGE"
    assert result.error.message == "Tool result exceeded the allowed size."


@pytest.mark.asyncio
async def test_output_serialization_failure_is_sanitized() -> None:
    executor = ToolExecutor(
        ToolRegistry([UnserializableTool()]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_unserializable",
            name="unserializable_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_EXECUTION_FAILED"
    assert result.error.message == "Tool execution failed."


@pytest.mark.parametrize(
    "value",
    (
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="positive-infinity"),
        pytest.param(float("-inf"), id="negative-infinity"),
    ),
)
@pytest.mark.asyncio
async def test_non_finite_tool_output_is_rejected_as_execution_failure(
    value: float,
) -> None:
    executor = ToolExecutor(
        ToolRegistry([NonFiniteResultTool(value)]),
        ToolExecutorOptions(timeout_seconds=1.0, max_result_bytes=4_096),
    )

    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="call_non_finite_output",
            name="non_finite_result_tool",
            arguments={},
        ),
        CONTEXT,
    )

    assert isinstance(result, ToolFailure)
    assert result.error.code == "TOOL_EXECUTION_FAILED"
    assert result.error.message == "Tool execution failed."


@pytest.mark.parametrize(
    ("timeout_seconds", "max_result_bytes", "message"),
    (
        pytest.param(0.0, 1, "timeout_seconds must be positive", id="zero-timeout"),
        pytest.param(-1.0, 1, "timeout_seconds must be positive", id="negative-timeout"),
        pytest.param(
            float("nan"),
            1,
            "timeout_seconds must be positive",
            id="nan-timeout",
        ),
        pytest.param(
            float("inf"),
            1,
            "timeout_seconds must be positive",
            id="positive-infinite-timeout",
        ),
        pytest.param(
            float("-inf"),
            1,
            "timeout_seconds must be positive",
            id="negative-infinite-timeout",
        ),
        pytest.param(True, 1, "timeout_seconds must be positive", id="boolean-timeout"),
        pytest.param("1.0", 1, "timeout_seconds must be positive", id="string-timeout"),
        pytest.param(1.0, 0, "max_result_bytes must be positive", id="zero-byte-limit"),
        pytest.param(
            1.0,
            -1,
            "max_result_bytes must be positive",
            id="negative-byte-limit",
        ),
        pytest.param(
            1.0,
            True,
            "max_result_bytes must be positive",
            id="boolean-byte-limit",
        ),
        pytest.param(
            1.0,
            1.5,
            "max_result_bytes must be positive",
            id="fractional-byte-limit",
        ),
        pytest.param(
            1.0,
            "4096",
            "max_result_bytes must be positive",
            id="string-byte-limit",
        ),
    ),
)
def test_executor_options_must_be_positive(
    timeout_seconds: object,
    max_result_bytes: object,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        ToolExecutorOptions(
            timeout_seconds=cast(float, timeout_seconds),
            max_result_bytes=cast(int, max_result_bytes),
        )


def test_executor_options_normalize_real_timeout_to_builtin_float() -> None:
    options = ToolExecutorOptions(
        timeout_seconds=cast(float, Fraction(3, 2)),
        max_result_bytes=4_096,
    )

    assert type(options.timeout_seconds) is float
    assert options.timeout_seconds == 1.5


@pytest.mark.parametrize(
    "value",
    (
        pytest.param(Fraction(1, 10**400), id="underflow-to-zero"),
        pytest.param(Fraction(10**400, 1), id="overflow"),
    ),
)
def test_executor_options_reject_real_timeout_that_cannot_be_safe_float(
    value: Fraction,
) -> None:
    with pytest.raises(ValueError, match="timeout_seconds must be positive"):
        ToolExecutorOptions(
            timeout_seconds=cast(float, value),
            max_result_bytes=4_096,
        )
