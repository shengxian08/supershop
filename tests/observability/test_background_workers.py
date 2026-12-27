import asyncio
from typing import cast

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client.parser import text_string_to_metric_families

from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.observability.background import drain_worker_tasks, managed_workers
from ecommerce_agent.observability.telemetry import BackgroundEvent, BackgroundWorker


@pytest.mark.asyncio
async def test_shutdown_finishes_active_cycle_without_claiming_another() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0
    completed = False

    async def operation() -> bool:
        nonlocal calls, completed
        calls += 1
        entered.set()
        await release.wait()
        completed = True
        return True

    manager = managed_workers(BackgroundWorker.PAYMENT, operation, interval=0.01, burst=20)
    await manager.__aenter__()
    await asyncio.wait_for(entered.wait(), 2)
    shutdown = asyncio.create_task(manager.__aexit__(None, None, None))
    await asyncio.sleep(0.03)
    assert not shutdown.done(), "Shutdown must give the active cycle a bounded drain window"
    release.set()
    await asyncio.wait_for(shutdown, 2)
    assert completed and calls == 1


def metric(telemetry: OtelTelemetry, name: str, worker: str, slot: int = 0) -> float:
    return next(
        sample.value
        for family in text_string_to_metric_families(telemetry.render_metrics().decode())
        for sample in family.samples
        if sample.name == name and sample.labels == {"worker_kind": worker, "slot": str(slot)}
    )


@pytest.mark.asyncio
async def test_failure_is_finite_and_loop_recovers_without_exception_spans() -> None:
    calls = 0
    recovered = asyncio.Event()
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)

    async def operation() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("PRIVATE_PROVIDER_TOKEN_AND_ORDER")
        recovered.set()
        return False

    try:
        async with managed_workers(
            BackgroundWorker.PAYMENT, operation, telemetry=telemetry, interval=0.01
        ):
            async with asyncio.timeout(2):
                await recovered.wait()
            assert metric(telemetry, "commerce_workers_expected", "payment") == 1
            assert metric(telemetry, "commerce_workers_active", "payment") == 1
            assert metric(telemetry, "commerce_worker_last_activity_seconds", "payment") > 0
            output = telemetry.render_metrics().decode()
            assert 'event="cycle_failed"' in output and "PRIVATE" not in output
        assert metric(telemetry, "commerce_workers_expected", "payment") == 0
        assert metric(telemetry, "commerce_workers_active", "payment") == 0
        assert exporter.get_finished_spans() == ()
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_cancelled_slot_remains_expected_until_lifespan_exit() -> None:
    telemetry = OtelTelemetry()
    entered = asyncio.Event()

    async def operation() -> bool:
        entered.set()
        await asyncio.Event().wait()
        return False

    try:
        async with managed_workers(
            BackgroundWorker.IMAGE, operation, telemetry=telemetry, interval=0.01, concurrency=2
        ):
            async with asyncio.timeout(2):
                await entered.wait()
            slot = next(t for t in asyncio.all_tasks() if t.get_name() == "commerce-image-worker-0")
            slot.cancel()
            with pytest.raises(asyncio.CancelledError):
                await slot
            assert metric(telemetry, "commerce_workers_active", "image", 0) == 0
            assert metric(telemetry, "commerce_workers_expected", "image", 0) == 1
            assert metric(telemetry, "commerce_workers_active", "image", 1) == 1
        assert metric(telemetry, "commerce_workers_expected", "image", 1) == 0
        assert metric(telemetry, "commerce_workers_active", "image", 1) == 0
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_metric_labels_are_closed_and_lifespans_isolated() -> None:
    first, second = OtelTelemetry(), OtelTelemetry()
    try:
        first.record_background_event(BackgroundWorker.REFUND, 0, BackgroundEvent.ENABLED)
        assert (
            'commerce_worker_events_total{event="cycle_failed",slot="0",worker_kind="refund"} 0.0'
            in first.render_metrics().decode()
        )
        with pytest.raises(ValueError):
            first.record_background_event(
                cast(BackgroundWorker, "PRIVATE_KIND"), 0, BackgroundEvent.STARTED
            )
        with pytest.raises(ValueError):
            first.record_background_event(BackgroundWorker.REFUND, True, BackgroundEvent.STARTED)
        with pytest.raises(ValueError):
            first.record_background_event(BackgroundWorker.REFUND, 2, BackgroundEvent.STARTED)
        with pytest.raises(ValueError):
            first.record_background_event(
                BackgroundWorker.REFUND, 0, cast(BackgroundEvent, "PRIVATE_FAILURE")
            )
        assert "PRIVATE" not in first.render_metrics().decode()
        assert 'worker_kind="refund"' not in second.render_metrics().decode()
        await first.aclose()
        first.record_background_event(BackgroundWorker.REFUND, 0, BackgroundEvent.STOPPED)
        assert first.render_metrics() == b""
    finally:
        await first.aclose()
        await second.aclose()


@pytest.mark.asyncio
async def test_cancelled_drain_still_cancels_and_joins_its_owned_worker() -> None:
    entered, closed, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def operation() -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    worker = asyncio.create_task(operation())
    await entered.wait()
    draining = asyncio.create_task(drain_worker_tasks([worker], stop, grace_seconds=2))
    try:
        await stop.wait()
        draining.cancel("shutdown-request")
        with pytest.raises(asyncio.CancelledError, match="shutdown-request"):
            await draining
        assert worker.done() and closed.is_set()
    finally:
        worker.cancel()
        await asyncio.gather(worker, draining, return_exceptions=True)


@pytest.mark.asyncio
async def test_repeated_drain_cancellation_cannot_interrupt_worker_cleanup_or_other_tasks() -> None:
    closing, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def operation() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            closing.set()
            await release.wait()
            closed.set()

    worker = asyncio.create_task(operation())
    unrelated = asyncio.create_task(asyncio.Event().wait())
    draining = asyncio.create_task(drain_worker_tasks([worker], asyncio.Event(), grace_seconds=0))
    try:
        await closing.wait()
        draining.cancel("first-shutdown-request")
        await asyncio.sleep(0)
        draining.cancel("second-shutdown-request")
        await asyncio.sleep(0)
        assert not draining.done(), "The owner must finish worker cleanup before propagating cancel"
        release.set()
        with pytest.raises(asyncio.CancelledError, match="first-shutdown-request"):
            await draining
        assert worker.done() and closed.is_set()
        assert unrelated.cancelling() == 0 and not unrelated.done()
    finally:
        release.set()
        worker.cancel()
        unrelated.cancel()
        await asyncio.gather(worker, unrelated, draining, return_exceptions=True)
