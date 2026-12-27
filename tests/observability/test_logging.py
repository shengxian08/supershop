import json
import logging
from collections.abc import Iterator
from uuid import UUID

import pytest

from ecommerce_agent.observability.logging import JsonFormatter, configure_logging

TRACE_ID = UUID("00000000-0000-0000-0000-000000000801")
RUN_ID = UUID("00000000-0000-0000-0000-000000000901")
TOOL_EXECUTION_ID = UUID("00000000-0000-0000-0000-000000000a01")


@pytest.fixture
def restore_project_logger() -> Iterator[None]:
    logger = logging.getLogger("ecommerce_agent")
    handlers = list(logger.handlers)
    level = logger.level
    propagate = logger.propagate
    # Each ownership test starts with an isolated logger. Pytest attaches extra
    # capture handlers to non-propagating loggers between setup and call phases.
    logger.handlers = []
    logger.propagate = True
    try:
        yield
    finally:
        logger.handlers[:] = handlers
        logger.setLevel(level)
        logger.propagate = propagate


def test_json_formatter_emits_only_safe_allowlisted_fields() -> None:
    record = logging.LogRecord(
        name="ecommerce_agent.api.routes.agent_chat",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="agent_chat_failed",
        args=(),
        exc_info=(RuntimeError, RuntimeError("secret exception text"), None),
    )
    record.trace_id = TRACE_ID
    record.run_id = str(RUN_ID)
    record.http_method = "POST"
    record.http_path = "/agent/chat"
    record.http_status = 500
    record.model_steps = 2
    record.tool_calls = 1
    record.tool_name = "get_order_status"
    record.model_step = 2
    record.error_code = "INTERNAL_ERROR"
    record.error_type = "RuntimeError"
    record.duration_ms = 12.5
    record.database_url = "postgresql://secret"
    record.user_message = "private message"
    record.tool_call_id = "model-controlled-private-id"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["event"] == "agent_chat_failed"
    assert payload["trace_id"] == str(TRACE_ID)
    assert payload["run_id"] == str(RUN_ID)
    assert payload["http_method"] == "POST"
    assert payload["http_path"] == "/agent/chat"
    assert payload["http_status"] == 500
    assert payload["model_steps"] == 2
    assert payload["tool_calls"] == 1
    assert payload["error_code"] == "INTERNAL_ERROR"
    assert payload["error_type"] == "RuntimeError"
    assert payload["duration_ms"] == 12.5
    assert "model_step" not in payload
    assert "tool_name" not in payload
    serialized = json.dumps(payload)
    assert "secret exception text" not in serialized
    assert "postgresql://secret" not in serialized
    assert "private message" not in serialized
    assert "model-controlled-private-id" not in serialized
    assert "traceback" not in serialized.lower()


def test_json_formatter_replaces_unknown_message_with_safe_event() -> None:
    private_message = "prompt=private message database=postgresql://secret"
    record = logging.LogRecord(
        name="ecommerce_agent.api.routes.agent_chat",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=private_message,
        args=(),
        exc_info=None,
    )

    payload = json.loads(JsonFormatter().format(record))

    assert payload["event"] == "unknown_event"
    assert private_message not in json.dumps(payload)


@pytest.mark.parametrize(
    ("event", "level"),
    (
        ("model_call_started", logging.INFO),
        ("model_call_completed", logging.INFO),
        ("model_call_failed", logging.WARNING),
        ("model_call_cancelled", logging.INFO),
        ("tool_execution_started", logging.INFO),
        ("tool_execution_completed", logging.INFO),
        ("tool_execution_failed", logging.WARNING),
        ("tool_execution_cancelled", logging.INFO),
    ),
)
def test_json_formatter_accepts_safe_event_specific_correlation(
    event: str,
    level: int,
) -> None:
    record = logging.LogRecord(
        name="ecommerce_agent.test",
        level=level,
        pathname=__file__,
        lineno=1,
        msg=event,
        args=(),
        exc_info=None,
    )
    record.trace_id = TRACE_ID
    record.run_id = RUN_ID
    record.model_step = 1
    record.duration_ms = 1.25
    record.tool_execution_id = TOOL_EXECUTION_ID
    record.tool_name = "get_order_status"
    record.error_code = (
        "MODEL_TIMEOUT" if event == "model_call_failed" else "TOOL_TIMEOUT"
    )
    record.error_type = "RuntimeError"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["trace_id"] == str(TRACE_ID)
    assert payload["run_id"] == str(RUN_ID)
    assert payload["model_step"] == 1
    if event.endswith("started"):
        assert "duration_ms" not in payload
    else:
        assert payload["duration_ms"] == 1.25
    if event.startswith("tool_"):
        assert payload["tool_execution_id"] == str(TOOL_EXECUTION_ID)
        assert payload["tool_name"] == "get_order_status"
    else:
        assert "tool_execution_id" not in payload
        assert "tool_name" not in payload
    if event.endswith("failed"):
        expected_error_code = (
            "MODEL_TIMEOUT" if event == "model_call_failed" else "TOOL_TIMEOUT"
        )
        assert payload["error_code"] == expected_error_code
        assert payload["error_type"] == "RuntimeError"
    else:
        assert "error_code" not in payload
        assert "error_type" not in payload


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("trace_id", "not-a-uuid"),
        ("run_id", str(RUN_ID)),
        ("run_id", ["unhashable"]),
        ("tool_execution_id", str(TOOL_EXECUTION_ID)),
        ("model_step", True),
        ("model_step", 0),
        ("tool_calls", -1),
        ("duration_ms", True),
        ("duration_ms", float("nan")),
        ("tool_name", "unsafe tool name"),
        ("error_code", ["unhashable"]),
    ),
)
def test_json_formatter_omits_invalid_event_metadata_without_raising(
    field: str,
    value: object,
) -> None:
    record = logging.LogRecord(
        name="ecommerce_agent.tools.executor",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="tool_execution_failed",
        args=(),
        exc_info=None,
    )
    record.tool_execution_id = TOOL_EXECUTION_ID
    record.model_step = 1
    record.duration_ms = 1.0
    record.error_code = "TOOL_TIMEOUT"
    setattr(record, field, value)

    payload = json.loads(JsonFormatter().format(record))

    assert field not in payload


def test_json_formatter_rejects_cross_event_and_unknown_event_extras() -> None:
    model_record = logging.LogRecord(
        name="ecommerce_agent.agent.runtime.runtime",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="model_call_completed",
        args=(),
        exc_info=None,
    )
    model_record.run_id = RUN_ID
    model_record.model_step = 1
    model_record.duration_ms = 1.0
    model_record.tool_execution_id = TOOL_EXECUTION_ID
    model_record.tool_name = "get_order_status"
    model_record.http_status = 200
    model_record.provider = "openai_responses"

    unknown_record = logging.LogRecord(
        name="ecommerce_agent.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="private-event",
        args=(),
        exc_info=None,
    )
    unknown_record.trace_id = TRACE_ID
    unknown_record.run_id = RUN_ID
    unknown_record.tool_execution_id = TOOL_EXECUTION_ID

    model_payload = json.loads(JsonFormatter().format(model_record))
    unknown_payload = json.loads(JsonFormatter().format(unknown_record))

    assert "tool_execution_id" not in model_payload
    assert "tool_name" not in model_payload
    assert "http_status" not in model_payload
    assert "provider" not in model_payload
    assert unknown_payload["event"] == "unknown_event"
    assert set(unknown_payload) == {"timestamp", "level", "logger", "event"}


@pytest.mark.parametrize(
    ("event", "invalid_code"),
    (
        ("model_call_failed", "TOOL_TIMEOUT"),
        ("tool_execution_failed", "MODEL_TIMEOUT"),
        ("agent_chat_failed", "TOOL_REJECTED"),
    ),
)
def test_json_formatter_enforces_closed_error_code_vocabulary(
    event: str,
    invalid_code: str,
) -> None:
    record = logging.LogRecord(
        name="ecommerce_agent.test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=event,
        args=(),
        exc_info=None,
    )
    record.error_code = invalid_code

    payload = json.loads(JsonFormatter().format(record))

    assert "error_code" not in payload


def test_json_formatter_rejects_unbounded_duration_and_unknown_http_method() -> None:
    completed = logging.LogRecord(
        name="ecommerce_agent.agent.runtime.runtime",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="model_call_completed",
        args=(),
        exc_info=None,
    )
    completed.duration_ms = 86_400_000.001
    request = logging.LogRecord(
        name="ecommerce_agent.api.routes.agent_chat",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="agent_chat_started",
        args=(),
        exc_info=None,
    )
    request.http_method = "TOOL_TIMEOUT"

    completed_payload = json.loads(JsonFormatter().format(completed))
    request_payload = json.loads(JsonFormatter().format(request))

    assert "duration_ms" not in completed_payload
    assert "http_method" not in request_payload


def test_json_formatter_bounds_provider_request_id_at_the_formatter_boundary() -> None:
    record = logging.LogRecord(
        name="ecommerce_agent.infrastructure.models.openai_responses",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="model_provider_failed",
        args=(),
        exc_info=None,
    )
    record.provider = "openai_responses"
    record.provider_error_category = "rate_limit"
    record.retryable = True
    record.provider_request_id = "evil\nrequest-id"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["provider"] == "openai_responses"
    assert payload["provider_error_category"] == "rate_limit"
    assert payload["retryable"] is True
    assert "provider_request_id" not in payload


def test_json_formatter_omits_unsafe_provider_failure_metadata_values() -> None:
    sentinels = {
        "provider": "provider-sentinel",
        "provider_error_category": "category-sentinel",
        "retryable": "retryable-sentinel",
        "http_status": "status-sentinel",
        "provider_request_id": "request-id-sentinel\n",
    }
    record = logging.LogRecord(
        name="ecommerce_agent.infrastructure.models.openai_responses",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="model_provider_failed",
        args=(),
        exc_info=None,
    )
    for field, value in sentinels.items():
        setattr(record, field, value)

    serialized = JsonFormatter().format(record)
    payload = json.loads(serialized)

    for field, value in sentinels.items():
        assert field not in payload
        assert value not in serialized


def test_json_formatter_omits_unhashable_provider_category_metadata() -> None:
    record = logging.LogRecord(
        name="ecommerce_agent.infrastructure.models.openai_responses",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="model_provider_failed",
        args=(),
        exc_info=None,
    )
    record.provider_error_category = ["unsafe-category-sentinel"]

    payload = json.loads(JsonFormatter().format(record))

    assert "provider_error_category" not in payload


@pytest.mark.parametrize("message", ("agent_chat_failed", "private-message-sentinel"))
def test_json_formatter_keeps_provider_metadata_provider_only_for_other_events(
    message: str,
) -> None:
    sentinels = {
        "provider": "cross-event-provider-sentinel",
        "provider_error_category": "cross-event-category-sentinel",
        "retryable": "cross-event-retryable-sentinel",
        "http_status": "cross-event-status-sentinel",
        "provider_request_id": "cross-event-request-id-sentinel",
    }
    record = logging.LogRecord(
        name="ecommerce_agent.api.routes.agent_chat",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )
    for field, value in sentinels.items():
        setattr(record, field, value)

    serialized = JsonFormatter().format(record)
    payload = json.loads(serialized)

    for field, value in sentinels.items():
        assert field not in payload
        assert value not in serialized


def test_json_formatter_keeps_valid_non_provider_http_status() -> None:
    record = logging.LogRecord(
        name="ecommerce_agent.api.routes.agent_chat",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="agent_chat_completed",
        args=(),
        exc_info=None,
    )
    record.http_status = 201

    payload = json.loads(JsonFormatter().format(record))

    assert payload["http_status"] == 201


class UnhashableString(str):
    __hash__ = None  # type: ignore[assignment]


@pytest.mark.parametrize(
    ("event", "field", "value"),
    [
        ("tool_execution_failed", "error_code", "TOOL_TIMEOUT"),
        ("model_provider_failed", "provider_error_category", "rate_limit"),
        ("model_provider_failed", "provider", "openai_responses"),
        ("model_provider_failed", "provider_request_id", "req_test"),
        ("agent_chat_started", "http_method", "POST"),
        ("agent_chat_started", "http_path", "/agent/chat"),
        ("agent_chat_started", "trace_id", "00000000-0000-0000-0000-000000000001"),
        ("tool_execution_started", "tool_name", "get_order_status"),
        ("model_call_failed", "error_type", "RuntimeError"),
    ],
)
def test_formatter_omits_string_subclass_metadata(
    event: str, field: str, value: str,
) -> None:
    record = logging.LogRecord("ecommerce_agent", logging.INFO, __file__, 1, event, (), None)
    setattr(record, field, UnhashableString(value))

    payload = json.loads(JsonFormatter().format(record))

    assert payload["event"] == event
    assert field not in payload


def test_formatter_treats_string_subclass_event_as_unknown() -> None:
    record = logging.LogRecord(
        "ecommerce_agent", logging.INFO, __file__, 1,
        UnhashableString("model_call_started"), (), None,
    )

    assert json.loads(JsonFormatter().format(record))["event"] == "unknown_event"


def test_configuration_is_idempotent_and_preserves_caller_handlers(
    restore_project_logger: None,
) -> None:
    del restore_project_logger
    logger = logging.getLogger("ecommerce_agent")
    caller_handler = logging.NullHandler()
    caller_handler.setLevel(logging.CRITICAL)
    caller_formatter = logging.Formatter("caller:%(message)s")
    caller_handler.setFormatter(caller_formatter)
    logger.addHandler(caller_handler)

    configure_logging("INFO")
    first_owned = [handler for handler in logger.handlers if handler is not caller_handler]
    configure_logging("DEBUG")
    second_owned = [handler for handler in logger.handlers if handler is not caller_handler]

    assert len(first_owned) == 1
    assert second_owned == first_owned
    assert logger.level == logging.DEBUG
    assert logger.propagate is False
    assert caller_handler in logger.handlers
    assert caller_handler.level == logging.CRITICAL
    assert caller_handler.formatter is caller_formatter


def test_configuration_removes_surplus_project_owned_handlers(
    restore_project_logger: None,
) -> None:
    del restore_project_logger
    logger = logging.getLogger("ecommerce_agent")
    configure_logging("INFO")
    owned_handler = next(iter(logger.handlers))
    duplicate_owned_handler = type(owned_handler)()
    logger.addHandler(duplicate_owned_handler)

    configure_logging("DEBUG")

    assert logger.handlers == [owned_handler]
