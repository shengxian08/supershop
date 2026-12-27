import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from numbers import Real
from time import perf_counter
from uuid import UUID, uuid4

from pydantic import ValidationError

from ecommerce_agent.agent.models.tasks import NEW_TASK_TOOLS, TASK_TOOLS
from ecommerce_agent.execution.trace import traced
from ecommerce_agent.observability.telemetry import (
    NoopTelemetry,
    SpanMetadata,
    SpanName,
    Telemetry,
)
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolError,
    ToolExecutionResult,
    ToolFailure,
    ToolSuccess,
    ToolValidationIssue,
    to_json_value,
    to_mutable_json_value,
)
from ecommerce_agent.tools.errors import (
    ToolArgumentValidationError,
    ToolRejectedError,
)
from ecommerce_agent.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


def _normalize_positive_finite_real(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError("timeout_seconds must be positive")
    try:
        normalized = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError("timeout_seconds must be positive") from None
    if not math.isfinite(normalized) or normalized <= 0:
        raise ValueError("timeout_seconds must be positive")
    return normalized


@dataclass(frozen=True, slots=True)
class ToolExecutorOptions:
    timeout_seconds: float
    max_result_bytes: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "timeout_seconds",
            _normalize_positive_finite_real(self.timeout_seconds),
        )
        if (
            isinstance(self.max_result_bytes, bool)
            or not isinstance(self.max_result_bytes, int)
            or self.max_result_bytes <= 0
        ):
            raise ValueError("max_result_bytes must be positive")


def _raise_if_cancellation_pending() -> None:
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError


def _failure(
    request: ToolCallRequest,
    *,
    code: str,
    message: str,
    retryable: bool = False,
    issues: tuple[ToolValidationIssue, ...] = (),
) -> ToolFailure:
    return ToolFailure(
        tool_call_id=request.tool_call_id,
        tool_name=request.name,
        error=ToolError(
            code=code,
            message=message,
            retryable=retryable,
            issues=issues,
        ),
    )


def _validation_issues(error: ValidationError) -> tuple[ToolValidationIssue, ...]:
    return tuple(
        ToolValidationIssue(
            path=tuple(detail["loc"]),
            code=detail["type"],
            message="Invalid value.",
        )
        for detail in error.errors(
            include_url=False,
            include_context=False,
            include_input=False,
        )
    )


def _serialized_size(value: JsonValue) -> int:
    serialized = json.dumps(
        to_mutable_json_value(value),
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return len(serialized.encode("utf-8"))


def _duration_ms(clock: Callable[[], float], started_at: float) -> float:
    return round(max(0.0, clock() - started_at) * 1_000, 3)


def _tool_event_fields(
    *,
    context: ToolContext,
    model_step: int | None,
    tool_execution_id: UUID,
    tool_name: str | None,
) -> dict[str, object]:
    fields: dict[str, object] = {"tool_execution_id": tool_execution_id}
    if isinstance(context.trace_id, UUID):
        fields["trace_id"] = context.trace_id
    if isinstance(context.run_id, UUID):
        fields["run_id"] = context.run_id
    if type(model_step) is int and model_step > 0:
        fields["model_step"] = model_step
    if tool_name is not None:
        fields["tool_name"] = tool_name
    return fields


class ToolExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        options: ToolExecutorOptions,
        *,
        tool_execution_id_factory: Callable[[], UUID] = uuid4,
        clock: Callable[[], float] = perf_counter,
        proposal_source_authorizer: Callable[[ToolContext, UUID], Awaitable[bool]] | None = None,
        telemetry: Telemetry | None = None,
        task_authorizer: Callable[[ToolContext], Awaitable[bool]] | None = None,
        filter_task_definitions: bool = True,
        policy_version: str | None = None,
    ) -> None:
        self._registry = registry
        self._proposal_source_authorizer = proposal_source_authorizer
        self._options = options
        self._tool_execution_id_factory = tool_execution_id_factory
        self._clock = clock
        self._telemetry = telemetry if telemetry is not None else NoopTelemetry()
        self._task_authorizer = task_authorizer
        self._filter_task_definitions = filter_task_definitions
        self._policy_version = policy_version

    def definitions(self, context: ToolContext | None = None) -> tuple[ToolDefinition, ...]:
        definitions = self._registry.definitions()
        if context is None:
            return definitions
        if context.task_mode and not self._filter_task_definitions:
            # Experimental discovery can be wider than a task. Execution always
            # applies permitted(); role and child scopes still constrain discovery.
            names = TASK_TOOLS["shopping"] | TASK_TOOLS["aftersales"]
            if context.task_mode == "merchant_ops":
                names = names | TASK_TOOLS["merchant_ops"]
            return tuple(
                d
                for d in definitions
                if d.name in names
                and (context.allowed_tools is None or d.name in context.allowed_tools)
            )
        return tuple(
            d
            for d in definitions
            if self.permitted(context, d.name)
            and (d.read_only or context.mutation_tools is None or d.name in context.mutation_tools)
        )

    @staticmethod
    def permitted(context: ToolContext, name: str) -> bool:
        if context.allowed_tools is not None and name not in context.allowed_tools:
            return False
        modes = context.task_modes or ((context.task_mode,) if context.task_mode else ())
        return (
            any(name in TASK_TOOLS[mode] for mode in modes) if modes else name not in NEW_TASK_TOOLS
        )

    async def task_access_allowed(self, context: ToolContext) -> bool:
        if context.task_mode != "merchant_ops" and "merchant_ops" not in context.task_modes:
            return True
        return await self._task_authorizer(context) if self._task_authorizer else False

    async def proposal_source_allowed(self, context: ToolContext, run_id: UUID) -> bool:
        return (
            await self._proposal_source_authorizer(context, run_id)
            if self._proposal_source_authorizer
            else False
        )

    def _audit_denial(
        self, context: ToolContext, tool_name: str, reason_code: str,
    ) -> None:
        if self._policy_version is not None:
            logger.warning("agent_policy_denied", extra={
                "policy_version": self._policy_version,
                "reason_code": reason_code,
                "run_id": context.run_id,
                "tool_name": tool_name,
            })

    async def execute(
        self,
        request: ToolCallRequest,
        context: ToolContext,
        *,
        model_step: int | None = None,
    ) -> ToolExecutionResult:
        tool_execution_id = self._tool_execution_id_factory()
        if not isinstance(tool_execution_id, UUID):
            raise TypeError("tool_execution_id_factory must return a UUID")
        name = request.name if self._registry.get(request.name) is not None else "unknown"
        with self._telemetry.span(
            SpanName.TOOL_EXECUTION,
            SpanMetadata(
                trace_id=context.trace_id,
                run_id=context.run_id,
                tool_execution_id=tool_execution_id,
                model_step=model_step,
                tool_name=name,
            ),
        ) as span:
            result = await self._execute(request, context, model_step, tool_execution_id)
            if isinstance(result, ToolFailure):
                span.set_metadata(
                    SpanMetadata(
                        status="error",
                        failure_category=result.error.code,
                        retryable=result.error.retryable,
                    )
                )
            return result

    @traced("tools", "工具权限校验与调用")
    async def _execute(
        self,
        request: ToolCallRequest,
        context: ToolContext,
        model_step: int | None,
        tool_execution_id: UUID,
    ) -> ToolExecutionResult:
        started_at = self._clock()
        if not self.permitted(context, request.name) or not await self.task_access_allowed(context):
            self._audit_denial(context, request.name, "TASK_ACCESS_DENIED")
            return _failure(
                request,
                code="TASK_ACCESS_DENIED",
                message="Task tools or current role do not permit this action.",
            )
        tool = self._registry.get(request.name)
        if (
            request.name == "propose_catalog_change"
            and context.catalog_operations is not None
            and request.arguments.get("operation") not in context.catalog_operations
        ):
            self._audit_denial(context, request.name, "INTENT_ACTION_NOT_REQUESTED")
            return _failure(
                request,
                code="INTENT_ACTION_NOT_REQUESTED",
                message="当前用户没有要求这项商品操作。请保留用户明确的修改与限制。",
            )
        if (
            tool is not None
            and not tool.definition.read_only
            and context.mutation_tools is not None
            and request.name not in context.mutation_tools
        ):
            self._audit_denial(context, request.name, "INTENT_ACTION_NOT_REQUESTED")
            return _failure(
                request,
                code="INTENT_ACTION_NOT_REQUESTED",
                message="当前请求只允许查询, 或该操作已有原提案; 请在原任务中继续。",
            )
        tool_name = request.name if tool is not None else None
        event_fields = _tool_event_fields(
            context=context,
            model_step=model_step,
            tool_execution_id=tool_execution_id,
            tool_name=tool_name,
        )
        logger.info("tool_execution_started", extra=event_fields)

        def log_terminal(
            event: str,
            level: int,
            *,
            error_code: str | None = None,
            error_type: str | None = None,
        ) -> None:
            terminal_fields = dict(event_fields)
            terminal_fields["duration_ms"] = _duration_ms(self._clock, started_at)
            if error_code is not None:
                terminal_fields["error_code"] = error_code
            if error_type is not None:
                terminal_fields["error_type"] = error_type
            logger.log(level, event, extra=terminal_fields)

        if tool is None:
            self._audit_denial(context, request.name, "UNKNOWN_TOOL")
            log_terminal(
                "tool_execution_failed",
                logging.WARNING,
                error_code="UNKNOWN_TOOL",
            )
            return _failure(
                request,
                code="UNKNOWN_TOOL",
                message="Requested tool is not available.",
            )

        tool_timeout = asyncio.timeout(self._options.timeout_seconds)
        try:
            try:
                async with tool_timeout:
                    output_model = await tool.invoke(
                        context=context,
                        arguments=request.arguments,
                    )
            except (Exception, asyncio.CancelledError):
                _raise_if_cancellation_pending()
                if tool_timeout.expired():
                    log_terminal(
                        "tool_execution_failed",
                        logging.WARNING,
                        error_code="TOOL_TIMEOUT",
                    )
                    return _failure(
                        request,
                        code="TOOL_TIMEOUT",
                        message="Tool execution timed out.",
                    )
                raise
            _raise_if_cancellation_pending()
            if tool_timeout.expired():
                log_terminal(
                    "tool_execution_failed",
                    logging.WARNING,
                    error_code="TOOL_TIMEOUT",
                )
                return _failure(
                    request,
                    code="TOOL_TIMEOUT",
                    message="Tool execution timed out.",
                )
            output = to_json_value(output_model.model_dump(mode="json"))
            serialized_size = _serialized_size(output)
        except ToolArgumentValidationError as error:
            self._audit_denial(context, request.name, "INVALID_TOOL_ARGUMENTS")
            log_terminal(
                "tool_execution_failed",
                logging.WARNING,
                error_code="INVALID_TOOL_ARGUMENTS",
            )
            return _failure(
                request,
                code="INVALID_TOOL_ARGUMENTS",
                message="Tool arguments are invalid.",
                issues=_validation_issues(error.validation_error),
            )
        except ToolRejectedError as error:
            self._audit_denial(context, request.name, "TOOL_REJECTED")
            log_terminal(
                "tool_execution_failed",
                logging.WARNING,
                error_code="TOOL_REJECTED",
            )
            return _failure(
                request,
                code=error.code,
                message=error.message,
                retryable=error.retryable,
            )
        except asyncio.CancelledError:
            log_terminal("tool_execution_cancelled", logging.INFO)
            raise
        except Exception as error:
            log_terminal(
                "tool_execution_failed",
                logging.ERROR,
                error_code="TOOL_EXECUTION_FAILED",
                error_type=type(error).__name__,
            )
            return _failure(
                request,
                code="TOOL_EXECUTION_FAILED",
                message="Tool execution failed.",
            )

        if serialized_size > self._options.max_result_bytes:
            log_terminal(
                "tool_execution_failed",
                logging.WARNING,
                error_code="TOOL_RESULT_TOO_LARGE",
            )
            return _failure(
                request,
                code="TOOL_RESULT_TOO_LARGE",
                message="Tool result exceeded the allowed size.",
            )
        log_terminal("tool_execution_completed", logging.INFO)
        return ToolSuccess(
            tool_call_id=request.tool_call_id,
            tool_name=request.name,
            output=output,
        )
