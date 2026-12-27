"""Per-lifespan OTel providers with closed metadata and bounded metric labels."""

import asyncio
import re
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from threading import Lock
from time import perf_counter, time
from uuid import UUID

from opentelemetry.context import Context
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import (
    NonRecordingSpan,
    Span,
    SpanContext,
    SpanKind,
    StatusCode,
    TraceFlags,
    set_span_in_context,
)
from prometheus_client import CollectorRegistry, generate_latest

from ecommerce_agent.observability.telemetry import (
    BackgroundEvent,
    BackgroundWorker,
    NoopTelemetry,
    SpanMetadata,
    SpanName,
    TelemetrySpan,
    WorkerEvent,
    safe_span_attributes,
)

_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-(00|01)")


def _remote_context(value: str | None) -> Context:
    match = _TRACEPARENT.fullmatch(value) if type(value) is str and len(value) == 55 else None
    if match is not None:
        trace_id, span_id = int(match[1], 16), int(match[2], 16)
        if trace_id and span_id:
            context = SpanContext(
                trace_id=trace_id, span_id=span_id, is_remote=True,
                trace_flags=TraceFlags(int(match[3], 16)),
            )
            return set_span_in_context(NonRecordingSpan(context), Context())
    return Context()


class _SafeExporter(SpanExporter):
    """Exporter failures are telemetry loss; never serialize external exceptions."""

    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            return self._exporter.export(spans)
        except Exception:
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        with suppress(Exception):
            self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        try:
            return self._exporter.force_flush(timeout_millis)
        except Exception:
            return False


class _SpanHandle:
    def __init__(self, span: Span) -> None:
        self._span = span
        self.attributes: dict[str, str | int | bool] = {"status": "ok"}
        self.trace_id = UUID(int=span.get_span_context().trace_id)
        self._span.set_attribute("trace_id", str(self.trace_id))

    def set_metadata(self, metadata: SpanMetadata) -> None:
        attributes = safe_span_attributes(metadata)
        request_trace_id = attributes.pop("trace_id", None)
        if request_trace_id is not None:
            attributes["request_trace_id"] = request_trace_id
        self.attributes.update(attributes)
        self._span.set_attributes(attributes)

    def end(self, duration: float) -> None:
        self._span.set_attributes(self.attributes)
        self._span.set_attribute("duration_ms", round(duration * 1000, 3))
        self._span.set_status(
            StatusCode.OK if self.attributes["status"] == "ok" else StatusCode.ERROR
        )


class OtelTelemetry:
    """Explicitly created and closed by the application; no global providers."""

    def __init__(
        self, *, exporter: SpanExporter | None = None, batch_export: bool = True,
    ) -> None:
        self._closed = False
        self._registry = CollectorRegistry(auto_describe=False)
        reader = PrometheusMetricReader(
            disable_target_info=True, scope_info_enabled=False, registry=self._registry,
        )
        resource = Resource({"service.name": "ecommerce-agent"})
        self._meters = MeterProvider(
            metric_readers=[reader], resource=resource, shutdown_on_exit=False,
        )
        self._traces = TracerProvider(
            resource=resource, sampler=ALWAYS_ON, shutdown_on_exit=False,
        )
        if exporter is not None:
            safe_exporter = _SafeExporter(exporter)
            processor = (
                BatchSpanProcessor(
                    safe_exporter, max_queue_size=256, max_export_batch_size=32,
                    schedule_delay_millis=1000, export_timeout_millis=2000,
                ) if batch_export else SimpleSpanProcessor(safe_exporter)
            )
            self._traces.add_span_processor(processor)
        self._tracer = self._traces.get_tracer("ecommerce-agent")
        meter = self._meters.get_meter("ecommerce-agent")
        self._calls = {
            SpanName.AGENT_RUN: meter.create_counter("agent_runs_total"),
            SpanName.MODEL_STEP: meter.create_counter("model_calls_total"),
            SpanName.TOOL_EXECUTION: meter.create_counter("tool_calls_total"),
            SpanName.READINESS_PROBE: meter.create_counter("database_readiness_total"),
        }
        self._durations = {
            SpanName.AGENT_RUN: meter.create_histogram("agent_run_duration", unit="s"),
            SpanName.MODEL_STEP: meter.create_histogram("model_call_duration", unit="s"),
            SpanName.TOOL_EXECUTION: meter.create_histogram("tool_call_duration", unit="s"),
        }
        self._auth_failures = meter.create_counter("auth_failures_total")
        self._active = meter.create_up_down_counter("active_runs")
        self._worker_events = meter.create_counter("durable_worker_events_total")
        self._workers_active = meter.create_up_down_counter("durable_workers_active")
        self._background_events = meter.create_counter("commerce_worker_events_total")
        self._background_expected = meter.create_up_down_counter("commerce_workers_expected")
        self._background_active = meter.create_up_down_counter("commerce_workers_active")
        self._background_activity: dict[tuple[BackgroundWorker, int], float] = {}
        self._background_lock = Lock()
        meter.create_observable_gauge(
            "commerce_worker_last_activity", unit="s",
            callbacks=[self._observe_background_activity],
        )
        self._workers_active.add(0)
        for event in WorkerEvent:
            self._worker_events.add(0, {"event": event.value})
        self._auth_failures.add(0)
        self._active.add(0)

    @contextmanager
    def span(
        self,
        name: SpanName,
        metadata: SpanMetadata | None = None,
        *,
        traceparent: str | None = None,
    ) -> Iterator[TelemetrySpan]:
        if not isinstance(name, SpanName):
            raise ValueError("Span name must be a registered operation.")
        if self._closed:
            with NoopTelemetry().span(name, metadata) as noop:
                yield noop
            return
        started_at = perf_counter()
        with self._tracer.start_as_current_span(
            name.value,
            context=_remote_context(traceparent) if name is SpanName.HTTP_REQUEST else None,
            kind=SpanKind.SERVER if name is SpanName.HTTP_REQUEST else SpanKind.INTERNAL,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            handle = _SpanHandle(span)
            if metadata is not None:
                handle.set_metadata(metadata)
            if name is SpanName.AGENT_RUN:
                self._active.add(1)
            try:
                yield handle
            except asyncio.CancelledError:
                handle.set_metadata(SpanMetadata(status="cancelled"))
                raise
            except BaseException:
                handle.set_metadata(SpanMetadata(status="error"))
                if "failure_category" not in handle.attributes:
                    handle.set_metadata(SpanMetadata(failure_category="INTERNAL_ERROR"))
                raise
            finally:
                duration = max(0.0, perf_counter() - started_at)
                handle.end(duration)
                self._record_completion(name, handle, duration)
                if name is SpanName.AGENT_RUN:
                    self._active.add(-1)

    def _record_completion(self, name: SpanName, handle: _SpanHandle, duration: float) -> None:
        labels: dict[str, str] = {"status": str(handle.attributes["status"])}
        if name is SpanName.TOOL_EXECUTION:
            labels["tool_name"] = str(handle.attributes.get("tool_name", "unknown"))
        if name in self._calls:
            self._calls[name].add(1, labels)
        if name in self._durations:
            self._durations[name].record(duration, labels)

    def record_auth_failure(self) -> None:
        if not self._closed:
            self._auth_failures.add(1)

    def record_worker_event(self, event: WorkerEvent) -> None:
        if not isinstance(event, WorkerEvent):
            raise ValueError("Worker event must be a registered operation.")
        if self._closed:
            return
        self._worker_events.add(1, {"event": event.value})
        if event is WorkerEvent.STARTED:
            self._workers_active.add(1)
        elif event is WorkerEvent.STOPPED:
            self._workers_active.add(-1)

    def record_background_event(
        self, worker: BackgroundWorker, slot: int, event: BackgroundEvent
    ) -> None:
        if (
            not isinstance(worker, BackgroundWorker) or not isinstance(event, BackgroundEvent)
            or type(slot) is not int or not 0 <= slot <= 1
        ):
            raise ValueError("Background event must use registered operations and slots")
        if self._closed:
            return
        labels = {"worker_kind": worker.value, "slot": str(slot)}
        self._background_events.add(1, labels | {"event": event.value})
        if event is BackgroundEvent.ENABLED:
            self._background_expected.add(1, labels)
            self._background_active.add(0, labels)
            for kind in (BackgroundEvent.CYCLE_SUCCEEDED, BackgroundEvent.CYCLE_FAILED):
                self._background_events.add(0, labels | {"event": kind.value})
        elif event is BackgroundEvent.DISABLED:
            self._background_expected.add(-1, labels)
        elif event is BackgroundEvent.STARTED:
            self._background_active.add(1, labels)
        elif event is BackgroundEvent.STOPPED:
            self._background_active.add(-1, labels)
        if event in (
            BackgroundEvent.ENABLED, BackgroundEvent.CYCLE_SUCCEEDED, BackgroundEvent.CYCLE_FAILED,
        ):
            with self._background_lock:
                self._background_activity[worker, slot] = time()

    def _observe_background_activity(self, options: CallbackOptions) -> Iterable[Observation]:
        with self._background_lock:
            snapshot = tuple(self._background_activity.items())
        return tuple(
            Observation(value, {"worker_kind": worker.value, "slot": str(slot)})
            for (worker, slot), value in snapshot
        )

    def render_metrics(self) -> bytes:
        return generate_latest(self._registry) if not self._closed else b""

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await asyncio.to_thread(self._shutdown)

    def _shutdown(self) -> None:
        try:
            self._traces.shutdown()
        finally:
            self._meters.shutdown()
