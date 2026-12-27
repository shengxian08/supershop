"""Small OTLP/HTTP adapter: standard protobuf, bounded batches, no response payload logs."""

from collections.abc import Sequence
from urllib.parse import urlsplit

import httpx
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

_MAX_EXPORT_BYTES = 262_144


class SafeOtlpHttpExporter(SpanExporter):
    """Borrows its HTTP client; the composition root owns that client's shutdown."""

    def __init__(self, *, client: httpx.Client, endpoint: str) -> None:
        valid = False
        try:
            parsed = urlsplit(endpoint)
            valid = (
                len(endpoint) <= 2048 and parsed.scheme == "https" and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and not parsed.query and not parsed.fragment
                and (parsed.port is None or 1 <= parsed.port <= 65535)
            )
        except (TypeError, ValueError):
            pass
        if not valid:
            raise ValueError("A valid HTTPS telemetry endpoint is required.")
        self._client = client
        self._endpoint = endpoint
        self._closed = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if self._closed or len(spans) > 32:
            return SpanExportResult.FAILURE
        try:
            body = encode_spans(spans).SerializeToString()
            if len(body) > _MAX_EXPORT_BYTES:
                return SpanExportResult.FAILURE
            with self._client.stream(
                "POST", self._endpoint, content=body,
                headers={"Content-Type": "application/x-protobuf", "Accept-Encoding": "identity"},
                follow_redirects=False, timeout=2.0,
            ) as response:
                return (
                    SpanExportResult.SUCCESS if response.status_code == 200
                    else SpanExportResult.FAILURE
                )
        except Exception:
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        self._closed = True

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True
