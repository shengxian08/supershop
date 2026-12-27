import json
import logging
import math
import re
from datetime import UTC, datetime
from numbers import Real
from typing import TextIO
from uuid import UUID

from ecommerce_agent.observability.telemetry import SAFE_TOOL_NAMES

_SAFE_EVENTS = frozenset({
    "demo_mode_started",
    "agent_runtime_failed",
    "model_provider_failed",
    "model_call_started",
    "model_call_completed",
    "model_call_failed",
    "model_call_cancelled",
    "shopping_metadata_rejected",
    "tool_execution_started",
    "tool_execution_completed",
    "tool_execution_failed",
    "tool_execution_cancelled",
    "agent_chat_started",
    "agent_chat_completed",
    "agent_chat_failed",
    "agent_chat_unauthenticated",
    "agent_policy_denied",
})
_UNKNOWN_EVENT = "unknown_event"
_EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "demo_mode_started": ("mode",),
    "agent_runtime_failed": (
        "trace_id", "run_id", "model_step", "tool_calls", "error_type",
    ),
    "model_provider_failed": (
        "provider", "provider_error_category", "retryable", "provider_request_id",
        "http_status",
    ),
    "model_call_started": ("trace_id", "run_id", "model_step"),
    "model_call_completed": ("trace_id", "run_id", "model_step", "duration_ms"),
    "model_call_failed": (
        "trace_id", "run_id", "model_step", "duration_ms", "error_code",
        "error_type",
    ),
    "model_call_cancelled": ("trace_id", "run_id", "model_step", "duration_ms"),
    "shopping_metadata_rejected": (
        "trace_id", "run_id", "model_step", "response_kind", "metadata_reason",
    ),
    "tool_execution_started": (
        "trace_id", "run_id", "model_step", "tool_execution_id", "tool_name",
    ),
    "tool_execution_completed": (
        "trace_id", "run_id", "model_step", "tool_execution_id", "tool_name",
        "duration_ms",
    ),
    "tool_execution_failed": (
        "trace_id", "run_id", "model_step", "tool_execution_id", "tool_name",
        "duration_ms", "error_code", "error_type",
    ),
    "tool_execution_cancelled": (
        "trace_id", "run_id", "model_step", "tool_execution_id", "tool_name",
        "duration_ms",
    ),
    "agent_chat_started": ("trace_id", "run_id", "http_method", "http_path", "duration_ms"),
    "agent_chat_completed": (
        "trace_id", "run_id", "session_id", "tenant_id", "customer_id", "http_method",
        "http_path", "http_status", "model_steps", "tool_calls", "duration_ms",
    ),
    "agent_chat_failed": (
        "trace_id", "run_id", "session_id", "tenant_id", "customer_id", "http_method",
        "http_path", "http_status", "model_steps", "tool_calls", "error_code",
        "error_type", "duration_ms",
    ),
    "agent_chat_unauthenticated": ("trace_id", "run_id", "http_status", "duration_ms"),
    "agent_policy_denied": ("policy_version", "reason_code", "run_id", "tool_name", "http_method"),
}
_POLICY_REASONS = frozenset({
    "QUALITY_PROFILE_MUTATION_DISABLED", "TASK_ACCESS_DENIED", "INTENT_ACTION_NOT_REQUESTED",
    "UNKNOWN_TOOL", "INVALID_TOOL_ARGUMENTS", "TOOL_REJECTED",
})
_SHOPPING_METADATA_REASONS = frozenset({
    "answer_json", "metadata_shape", "missing_revision_fields", "protocol_version",
    "missing_decision", "current_evidence", "semantic_contract",
})
_AUDIT_TOOL_NAMES = SAFE_TOOL_NAMES | {
    "portfolio_buy_now", "get_managed_order", "get_managed_refund", "list_customer_orders",
}
_AGENT_CHAT_EVENTS = frozenset(
    {"agent_chat_started", "agent_chat_completed", "agent_chat_failed",
     "agent_chat_unauthenticated"}
)
_MODEL_PROVIDER_NAME = "openai_responses"
_MODEL_PROVIDER_ERROR_CATEGORIES = frozenset(
    {
        "transport_error",
        "http_error",
        "rate_limit",
        "insufficient_quota",
        "invalid_content_length",
        "body_too_large",
        "unsupported_content_encoding",
        "invalid_request",
        "invalid_response",
        "invalid_json",
    }
)
_MAX_COUNT = 2_147_483_647
_MAX_DURATION_MS = 86_400_000.0
_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
_ERROR_TYPE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}$")
_HTTP_METHODS = frozenset(
    {"CONNECT", "DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT", "TRACE"}
)
_MODEL_CALL_ERROR_CODES = frozenset({"MODEL_TIMEOUT", "MODEL_PROVIDER_FAILED"})
_TOOL_EXECUTION_ERROR_CODES = frozenset(
    {
        "UNKNOWN_TOOL",
        "INVALID_TOOL_ARGUMENTS",
        "TOOL_REJECTED",
        "TOOL_TIMEOUT",
        "TOOL_RESULT_TOO_LARGE",
        "TOOL_EXECUTION_FAILED",
    }
)
_AGENT_CHAT_ERROR_CODES = frozenset(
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
        "INVALID_REQUEST",
        "INTERNAL_ERROR",
    }
)


def _safe_uuid(value: object, *, allow_string: bool) -> str | None:
    if isinstance(value, UUID):
        return str(value)
    if not allow_string or type(value) is not str:
        return None
    try:
        parsed = UUID(value)
    except (AttributeError, TypeError, ValueError):
        return None
    return str(parsed) if value == str(parsed) else None


def _safe_count(value: object, *, positive: bool = False) -> int | None:
    lower_bound = 1 if positive else 0
    if type(value) is int and lower_bound <= value <= _MAX_COUNT:
        return value
    return None


def _safe_duration(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        normalized = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if (
        not math.isfinite(normalized)
        or normalized < 0
        or normalized > _MAX_DURATION_MS
    ):
        return None
    return value if isinstance(value, (int, float)) else normalized


def _safe_identifier(value: object, pattern: re.Pattern[str]) -> str | None:
    if type(value) is str and pattern.fullmatch(value):
        return value
    return None


def _safe_http_text(value: object, *, max_length: int) -> str | None:
    if (
        type(value) is str
        and 0 < len(value) <= max_length
        and all(0x20 <= ord(character) <= 0x7E for character in value)
    ):
        return value
    return None


def _safe_error_code(event: str, value: object) -> str | None:
    allowed_codes: frozenset[str]
    if event == "model_call_failed":
        allowed_codes = _MODEL_CALL_ERROR_CODES
    elif event == "tool_execution_failed":
        allowed_codes = _TOOL_EXECUTION_ERROR_CODES
    elif event == "agent_chat_failed":
        allowed_codes = _AGENT_CHAT_ERROR_CODES
    else:
        return None
    return value if type(value) is str and value in allowed_codes else None


def _safe_provider_request_id(value: object) -> str | None:
    if (
        type(value) is str
        and bool(value.strip())
        and len(value) <= 512
        and all(0x20 <= ord(character) <= 0x7E for character in value)
    ):
        return value
    return None


def _safe_http_status(value: object) -> int | None:
    if type(value) is int and 100 <= value <= 599:
        return value
    return None


def _safe_model_provider_field(field: str, value: object) -> str | int | bool | None:
    if field == "provider":
        return (
            _MODEL_PROVIDER_NAME
            if type(value) is str and value == _MODEL_PROVIDER_NAME
            else None
        )
    if field == "provider_error_category":
        return (
            value
            if type(value) is str and value in _MODEL_PROVIDER_ERROR_CATEGORIES
            else None
        )
    if field == "retryable":
        return value if type(value) is bool else None
    if field == "http_status":
        return _safe_http_status(value)
    if field == "provider_request_id":
        return _safe_provider_request_id(value)
    return None


def _safe_event_field(
    event: str,
    field: str,
    value: object,
) -> str | int | float | bool | None:
    if event == "shopping_metadata_rejected":
        if field == "metadata_reason":
            return value if type(value) is str and value in _SHOPPING_METADATA_REASONS else None
        if field == "response_kind":
            return value if type(value) is str and value in {"answer", "tool"} else None
    if event == "agent_policy_denied":
        if field == "policy_version":
            return "quality-v1" if value == "quality-v1" else None
        if field == "reason_code":
            return value if type(value) is str and value in _POLICY_REASONS else None
        if field == "tool_name":
            return value if type(value) is str and value in _AUDIT_TOOL_NAMES else "unknown"
    if event == "demo_mode_started" and field == "mode":
        return value if type(value) is str and value in {"deterministic", "openai"} else None
    if field in {"trace_id", "run_id", "session_id", "tenant_id", "customer_id"}:
        return _safe_uuid(value, allow_string=event in _AGENT_CHAT_EVENTS)
    if field == "tool_execution_id":
        return _safe_uuid(value, allow_string=False)
    if field == "model_step":
        return _safe_count(value, positive=event.startswith(("model_call_", "tool_execution_")))
    if field in {"model_steps", "tool_calls"}:
        return _safe_count(value)
    if field == "duration_ms":
        return _safe_duration(value)
    if field == "tool_name":
        return _safe_identifier(value, _TOOL_NAME_PATTERN)
    if field == "error_code":
        return _safe_error_code(event, value)
    if field == "error_type":
        return _safe_identifier(value, _ERROR_TYPE_PATTERN)
    if field == "http_method":
        return value if type(value) is str and value in _HTTP_METHODS else None
    if field == "http_path":
        return _safe_http_text(value, max_length=512)
    if field == "http_status":
        return _safe_http_status(value)
    if event == "model_provider_failed":
        return _safe_model_provider_field(field, value)
    return None


class JsonFormatter(logging.Formatter):
    def __init__(self, *, production_safe: bool = False) -> None:
        super().__init__()
        self._production_safe = production_safe

    def format(self, record: logging.LogRecord) -> str:
        event = (
            record.msg
            if type(record.msg) is str and record.msg in _SAFE_EVENTS
            else _UNKNOWN_EVENT
        )
        payload: dict[str, str | int | float | bool | None] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": "ecommerce_agent" if self._production_safe else record.name,
            "event": event,
        }
        for field in _EVENT_FIELDS.get(event, ()):
            if self._production_safe and field in {
                "tenant_id", "customer_id", "http_path", "error_type", "provider_request_id",
            }:
                continue
            if hasattr(record, field):
                value = getattr(record, field)
                safe_value = _safe_event_field(event, field, value)
                if (
                    self._production_safe and field == "tool_name"
                    and event != "agent_policy_denied"
                    and safe_value not in SAFE_TOOL_NAMES
                ):
                    safe_value = "unknown"
                if safe_value is not None:
                    payload[field] = safe_value
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )


class _ProjectJsonHandler(logging.StreamHandler[TextIO]):
    """Marker type for the one handler owned by this package."""


def configure_logging(level: str, *, production_safe: bool = False) -> None:
    if production_safe:
        _silence_transport_logging()
    project_logger = logging.getLogger("ecommerce_agent")
    owned = [
        handler
        for handler in project_logger.handlers
        if isinstance(handler, _ProjectJsonHandler)
    ]
    if owned:
        handler = owned[0]
        for surplus_handler in owned[1:]:
            project_logger.removeHandler(surplus_handler)
            surplus_handler.close()
    else:
        handler = _ProjectJsonHandler()
        project_logger.addHandler(handler)
    handler.setLevel(level)
    handler.setFormatter(JsonFormatter(production_safe=production_safe))
    project_logger.setLevel(level)
    project_logger.propagate = False


def _silence_transport_logging() -> None:
    """Production owns transport logging policy for this process.

    These libraries emit raw URLs, headers and exceptions outside our event schema.
    Parent levels alone do not filter propagated child records. Stop propagation at
    each namespace and silence already-created children, including their handlers.
    Caller handlers are detached without being closed; root logging is untouched.
    """
    namespaces = ("httpx", "httpcore", "uvicorn.access")
    names = set(namespaces) | {
        name for name in logging.Logger.manager.loggerDict
        if any(name.startswith(prefix + ".") for prefix in namespaces)
    }
    for name in names:
        logger = logging.getLogger(name)
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False
        logger.disabled = True
        logger.setLevel(logging.CRITICAL + 1)
