from collections.abc import Sequence

import httpx
import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ecommerce_agent.infrastructure.otlp import SafeOtlpHttpExporter
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.observability.telemetry import SpanName


class ExplodingExporter(SpanExporter):
    def __init__(self) -> None:
        self.closed = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise RuntimeError("private-exporter-error")

    def shutdown(self) -> None:
        self.closed = True
        raise RuntimeError("private-exporter-shutdown")


@pytest.mark.asyncio
async def test_export_failure_cannot_break_chat_or_leak_external_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    exporter = ExplodingExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    with telemetry.span(SpanName.AGENT_RUN):
        pass
    assert "agent_runs_total" in telemetry.render_metrics().decode()
    await telemetry.aclose()
    await telemetry.aclose()
    assert exporter.closed
    assert "private-exporter" not in caplog.text


@pytest.mark.asyncio
async def test_otlp_export_uses_borrowed_client_bounded_safe_protobuf_without_reading_error_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class MustNotRead(httpx.SyncByteStream):
        def __iter__(self):  # type: ignore[no-untyped-def]
            raise AssertionError("OTLP response bodies must not be consumed or logged")
            yield b""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(503, stream=MustNotRead())

    memory = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=memory, batch_export=False)
    with telemetry.span(SpanName.AGENT_RUN):
        pass
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        exporter = SafeOtlpHttpExporter(client=client, endpoint="https://collector.example.test/v1/traces")
        assert exporter.export(memory.get_finished_spans()) is SpanExportResult.FAILURE
        exporter.shutdown()
        assert not client.is_closed
    await telemetry.aclose()
    assert len(requests) == 1
    assert requests[0].headers["content-type"] == "application/x-protobuf"
    assert "authorization" not in requests[0].headers
    assert "503" not in caplog.text


@pytest.mark.parametrize("endpoint", [
    "http://collector.example.test", "https://user:private@collector.example.test",
    "https://collector.example.test/v1/traces?token=private", "https://collector.example.test/#private",
])
def test_otlp_rejects_unsafe_configuration_without_reflecting_endpoint(endpoint: str) -> None:
    with httpx.Client() as client, pytest.raises(ValueError) as captured:
        SafeOtlpHttpExporter(client=client, endpoint=endpoint)
    assert "private" not in str(captured.value)
