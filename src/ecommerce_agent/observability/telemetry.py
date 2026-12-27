"""SDK-free observability port: only finite names and safe metadata cross it."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4


class SpanName(StrEnum):
    HTTP_REQUEST = "http.request"
    AGENT_SESSION = "agent.session"
    AGENT_RUN = "agent.run"
    MODEL_STEP = "model.step"
    TOOL_EXECUTION = "tool.execution"
    DATABASE_PERSISTENCE = "database.persistence"
    READINESS_PROBE = "readiness.probe"


class WorkerEvent(StrEnum):
    STARTED = "started"
    STOPPED = "stopped"
    IDLE = "idle"
    CLAIMED = "claimed"
    POLL_FAILED = "poll_failed"
    EXECUTION_FAILED = "execution_failed"
    COMPLETED = "completed"


class BackgroundWorker(StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"
    REFUND_NOTIFICATION = "refund_notification"
    PAYMENT_REVIEW = "payment_review"
    REFUND_REVIEW = "refund_review"
    TRADE_BILL = "trade_bill"
    RESERVATION_EXPIRY = "reservation_expiry"
    IMAGE = "image"


class BackgroundEvent(StrEnum):
    ENABLED = "enabled"
    DISABLED = "disabled"
    STARTED = "started"
    STOPPED = "stopped"
    CYCLE_SUCCEEDED = "cycle_succeeded"
    CYCLE_FAILED = "cycle_failed"


SAFE_TOOL_NAMES = frozenset(
    {
        "get_cart",
        "propose_cart_change",
        "get_order_status",
        "get_order",
        "search_products",
        "get_product_detail",
        "unknown",
        "list_managed_orders",
        "propose_order_dispatch",
        "propose_order_dispatch_batch",
        "list_managed_products",
        "get_managed_product",
        "propose_catalog_change",
        "propose_image_task",
        "search_products_filtered",
        "compare_products",
        "quote_purchase_plan",
        "search_policy",
        "get_aftersales_context",
        "prepare_aftersales_request",
        "get_merchant_overview",
    }
)
SAFE_STATUSES = frozenset({"ok", "error", "cancelled", "interrupted"})
SAFE_FAILURE_CATEGORIES = frozenset(
    {
        "RUN_TIMEOUT",
        "MODEL_TIMEOUT",
        "MODEL_PROVIDER_FAILED",
        "MAX_STEPS_EXCEEDED",
        "MAX_TOOL_CALLS_EXCEEDED",
        "DUPLICATE_TOOL_CALL_ID",
        "DUPLICATE_TOOL_CALL",
        "INVALID_MODEL_RESPONSE",
        "MODEL_ANSWER_TOO_LARGE",
        "INTERNAL_ERROR",
        "INTERRUPTED",
        "UNKNOWN_TOOL",
        "INVALID_TOOL_ARGUMENTS",
        "TOOL_REJECTED",
        "TOOL_TIMEOUT",
        "TOOL_RESULT_TOO_LARGE",
        "TOOL_EXECUTION_FAILED",
        "AUTHENTICATION_REQUIRED",
        "SESSION_NOT_FOUND",
        "SESSION_BUSY",
        "REQUEST_IN_PROGRESS",
        "REQUEST_CONFLICT",
        "SESSION_CLOSED",
        "SESSION_LIMIT_REACHED",
        "ACTOR_NOT_PROVISIONED",
        "STORAGE_UNAVAILABLE",
        "NOT_READY",
        "INVALID_REQUEST",
        "TASK_ACCESS_DENIED",
    }
)


@dataclass(frozen=True, slots=True)
class SpanMetadata:
    trace_id: UUID | None = None
    run_id: UUID | None = None
    session_id: UUID | None = None
    tool_execution_id: UUID | None = None
    model_step: int | None = None
    tool_name: str | None = None
    status: str | None = None
    failure_category: str | None = None
    retryable: bool | None = None
    http_status: int | None = None


def safe_span_attributes(metadata: SpanMetadata) -> dict[str, str | int | bool]:
    values: dict[str, str | int | bool] = {}
    for name in ("trace_id", "run_id", "session_id", "tool_execution_id"):
        value = getattr(metadata, name)
        if isinstance(value, UUID):
            values[name] = str(value)
    if type(metadata.model_step) is int and 1 <= metadata.model_step <= 1000:
        values["model_step"] = metadata.model_step
    if metadata.tool_name is not None:
        values["tool_name"] = (
            metadata.tool_name
            if type(metadata.tool_name) is str and metadata.tool_name in SAFE_TOOL_NAMES
            else "unknown"
        )
    if type(metadata.status) is str and metadata.status in SAFE_STATUSES:
        values["status"] = metadata.status
    if metadata.failure_category is not None:
        values["failure_category"] = (
            metadata.failure_category
            if type(metadata.failure_category) is str
            and metadata.failure_category in SAFE_FAILURE_CATEGORIES
            else "INTERNAL_ERROR"
        )
    if type(metadata.retryable) is bool:
        values["retryable"] = metadata.retryable
    if type(metadata.http_status) is int and 100 <= metadata.http_status <= 599:
        values["http_status"] = metadata.http_status
    return values


class TelemetrySpan(Protocol):
    @property
    def trace_id(self) -> UUID: ...

    def set_metadata(self, metadata: SpanMetadata) -> None: ...


class Telemetry(Protocol):
    def span(
        self,
        name: SpanName,
        metadata: SpanMetadata | None = None,
        *,
        traceparent: str | None = None,
    ) -> AbstractContextManager[TelemetrySpan]: ...

    def record_auth_failure(self) -> None: ...

    def record_worker_event(self, event: WorkerEvent) -> None: ...

    def record_background_event(
        self, worker: BackgroundWorker, slot: int, event: BackgroundEvent
    ) -> None: ...

    def render_metrics(self) -> bytes: ...


class _NoopSpan:
    def __init__(self, metadata: SpanMetadata | None) -> None:
        self.trace_id = metadata.trace_id if metadata and metadata.trace_id else uuid4()

    def set_metadata(self, metadata: SpanMetadata) -> None:
        pass


class NoopTelemetry:
    @contextmanager
    def span(
        self,
        name: SpanName,
        metadata: SpanMetadata | None = None,
        *,
        traceparent: str | None = None,
    ) -> Iterator[TelemetrySpan]:
        yield _NoopSpan(metadata)

    def record_auth_failure(self) -> None:
        pass

    def record_worker_event(self, event: WorkerEvent) -> None:
        pass

    def record_background_event(
        self, worker: BackgroundWorker, slot: int, event: BackgroundEvent
    ) -> None:
        pass

    def render_metrics(self) -> bytes:
        return b""
