import json
import logging
from io import StringIO
from uuid import uuid4

import httpx
import pytest

from ecommerce_agent.infrastructure.otlp import SafeOtlpHttpExporter
from ecommerce_agent.observability.logging import JsonFormatter, configure_logging


def test_production_formatter_omits_raw_claims_paths_provider_headers_and_error_types() -> None:
    formatter = JsonFormatter(production_safe=True)
    record = logging.LogRecord(
        "ecommerce_agent.private-logger", logging.ERROR, "", 1, "agent_chat_failed", (), None
    )
    trace_id, run_id, session_id = uuid4(), uuid4(), uuid4()
    record.trace_id, record.run_id, record.session_id = trace_id, run_id, session_id
    record.tenant_id = uuid4()
    record.customer_id = uuid4()
    record.http_path = "/private-order"
    record.error_type = "PrivateException"
    record.http_status = 500
    record.error_code = "INTERNAL_ERROR"
    payload = json.loads(formatter.format(record))
    assert payload["session_id"] == str(session_id)
    assert payload["run_id"] == str(run_id)
    assert payload["trace_id"] == str(trace_id)
    assert not {"tenant_id", "customer_id", "http_path", "error_type"} & payload.keys()
    assert "private" not in formatter.format(record).lower()
    record.msg = "model_provider_failed"
    record.provider_request_id = "private-prompt-from-untrusted-response-header"
    assert "private" not in formatter.format(record).lower()


def test_production_suppresses_transport_urls_headers_and_access_logs_at_debug(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    names = ("ecommerce_agent", "httpx", "httpcore", "httpcore.connection", "uvicorn.access")
    output = StringIO()
    handler = logging.StreamHandler(output)
    for name in names:
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "handlers", [] if name == "ecommerce_agent" else [handler])
        monkeypatch.setattr(logger, "disabled", False)
        monkeypatch.setattr(logger, "level", logging.DEBUG)
        monkeypatch.setattr(logger, "propagate", True)
    caplog.set_level(logging.DEBUG)
    configure_logging("DEBUG", production_safe=True)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
        exporter = SafeOtlpHttpExporter(
            client=client,
            endpoint="https://collector.example.test/private-collector-path",
        )
        exporter.export(())
    logging.getLogger("httpcore.connection").debug("private-httpcore-header")
    logging.getLogger("uvicorn.access").info("private-access-path")
    # A library child created after configuration also stops at the silenced namespace.
    logging.getLogger("httpcore.phase2a_late_child").warning("private-late-child")
    assert "private" not in output.getvalue() + caplog.text
