import asyncio
from uuid import uuid4

import pytest

from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.observability.telemetry import SpanMetadata, SpanName, WorkerEvent


@pytest.mark.asyncio
async def test_each_app_owns_isolated_bounded_metrics() -> None:
    first, second = OtelTelemetry(), OtelTelemetry()
    try:
        with first.span(SpanName.AGENT_RUN, SpanMetadata(run_id=uuid4())):
            active = first.render_metrics().decode()
            assert "active_runs 1.0" in active
            with first.span(SpanName.MODEL_STEP, SpanMetadata(model_step=1)):
                pass
        output = first.render_metrics().decode()
        assert 'agent_runs_total{status="ok"} 1.0' in output
        assert 'model_calls_total{status="ok"} 1.0' in output
        assert "active_runs 0.0" in output
        assert "run_id" not in output and "session_id" not in output
        assert 'agent_runs_total{status="ok"} 1.0' not in second.render_metrics().decode()
    finally:
        await first.aclose()
        await second.aclose()


@pytest.mark.asyncio
async def test_spans_keep_safe_ids_and_never_record_exception_payload() -> None:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    run_id, session_id = uuid4(), uuid4()
    sentinel = "PRIVATE_JWT_PROMPT_EXCEPTION_order_123"
    try:
        with pytest.raises(ValueError, match=sentinel), telemetry.span(
            SpanName.HTTP_REQUEST, SpanMetadata(run_id=run_id, session_id=session_id)
        ) as root, telemetry.span(SpanName.MODEL_STEP, SpanMetadata(model_step=1)):
            raise ValueError(sentinel)
        spans = exporter.get_finished_spans()
        assert len(spans) == 2
        assert all(not span.events for span in spans)
        assert all(sentinel not in str(span.attributes) for span in spans)
        assert all(span.status.description is None for span in spans)
        assert all(span.context is not None and span.context.trace_id == root.trace_id.int
                   for span in spans)
        assert spans[-1].attributes is not None
        assert spans[-1].attributes["run_id"] == str(run_id)
        assert spans[-1].attributes["session_id"] == str(session_id)
        assert spans[0].parent is not None
        assert spans[-1].context is not None
        assert spans[0].parent.span_id == spans[-1].context.span_id
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_untrusted_metadata_cannot_increase_label_cardinality() -> None:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    try:
        for index in range(25):
            with telemetry.span(
                SpanName.TOOL_EXECUTION, SpanMetadata(tool_name=f"secret-tool-{index}")
            ) as span:
                span.set_metadata(SpanMetadata(status="error", failure_category=f"private-{index}"))
        output = telemetry.render_metrics().decode()
        assert 'tool_calls_total{status="error",tool_name="unknown"} 25.0' in output
        assert "secret-tool" not in output and "private-" not in output
        for finished in exporter.get_finished_spans():
            assert "secret-tool" not in str(finished.attributes)
            assert "private-" not in str(finished.attributes)
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_cancelled_run_decrements_active_without_swallowing_cancellation() -> None:
    telemetry = OtelTelemetry()
    try:
        with pytest.raises(asyncio.CancelledError), telemetry.span(SpanName.AGENT_RUN):
            raise asyncio.CancelledError("private-cancellation")
        output = telemetry.render_metrics().decode()
        assert 'agent_runs_total{status="cancelled"} 1.0' in output
        assert "active_runs 0.0" in output
        assert "private-cancellation" not in output
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_only_valid_traceparent_is_accepted_without_baggage() -> None:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    trace_id = uuid4()
    parent_id = "0123456789abcdef"
    try:
        with telemetry.span(
            SpanName.HTTP_REQUEST, traceparent=f"00-{trace_id.hex}-{parent_id}-01"
        ) as span:
            assert span.trace_id == trace_id
        with telemetry.span(SpanName.HTTP_REQUEST, traceparent="private-invalid-parent") as fresh:
            assert fresh.trace_id != trace_id
        spans = exporter.get_finished_spans()
        assert spans[0].parent is not None and spans[0].parent.is_remote
        assert spans[0].parent.span_id == int(parent_id, 16)
        assert spans[1].parent is None
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_background_trace_keeps_original_request_correlation() -> None:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    original_trace = uuid4()
    try:
        with (
            telemetry.span(SpanName.AGENT_RUN, SpanMetadata(trace_id=original_trace)) as root,
            telemetry.span(SpanName.MODEL_STEP, SpanMetadata(trace_id=original_trace)),
        ):
            pass
        assert root.trace_id != original_trace
        for span in exporter.get_finished_spans():
            assert span.context is not None and span.context.trace_id == root.trace_id.int
            assert span.attributes is not None
            assert span.attributes["trace_id"] == str(root.trace_id)
            assert span.attributes.get("request_trace_id") == str(original_trace)
        assert str(original_trace) not in telemetry.render_metrics().decode()
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_worker_metrics_are_finite_isolated_and_closed_with_lifespan() -> None:
    from typing import cast

    first, second = OtelTelemetry(), OtelTelemetry()
    try:
        first.record_worker_event(WorkerEvent.STARTED)
        first.record_worker_event(WorkerEvent.CLAIMED)
        first.record_worker_event(WorkerEvent.COMPLETED)
        first.record_worker_event(WorkerEvent.STOPPED)
        with pytest.raises(ValueError, match="registered operation"):
            first.record_worker_event(cast(WorkerEvent, "PRIVATE_UNTRUSTED_EVENT"))
        output = first.render_metrics().decode()
        assert 'durable_worker_events_total{event="claimed"} 1.0' in output
        assert 'durable_worker_events_total{event="completed"} 1.0' in output
        assert "durable_workers_active 0.0" in output
        assert "PRIVATE" not in output
        assert (
            'durable_worker_events_total{event="claimed"} 0.0'
            in second.render_metrics().decode()
        )
        await first.aclose()
        first.record_worker_event(WorkerEvent.STARTED)
        assert first.render_metrics() == b""
    finally:
        await first.aclose()
        await second.aclose()
