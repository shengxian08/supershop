import asyncio
from uuid import UUID

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.sessions.models import (
    ClaimedRun,
    DurableInput,
    ExistingRun,
    RunView,
    SessionOwner,
)
from ecommerce_agent.sessions.progress import Progress
from tests.agent.application.test_persistent_service import RecordingRunner, RecordingStore


class PollingStore(RecordingStore):
    def __init__(self) -> None:
        super().__init__()
        self.unavailable = False
        self.polled = asyncio.Event()

    async def interrupt_expired_runs(self, *, limit: int = 1000) -> int:
        return 0

    async def claim_next(self) -> ClaimedRun | None:
        self.polled.set()
        if self.unavailable:
            raise RuntimeError("PRIVATE_DATABASE_CREDENTIAL_AND_PROMPT")
        return None

    async def get_request_input(self, owner: SessionOwner, request_id: UUID) -> DurableInput:
        raise AssertionError("not used by idle worker")

    async def get_request_result(self, owner: SessionOwner, request_id: UUID) -> ExistingRun:
        raise AssertionError("not used by idle worker")

    async def update_claim_progress(
        self, owner: SessionOwner, request_id: UUID, progress: Progress, claim_token: UUID
    ) -> RunView:
        raise AssertionError("not used by idle worker")


@pytest.mark.asyncio
async def test_queue_failure_is_visible_and_workers_recover_without_model_call() -> None:
    store = PollingStore()
    store.unavailable = True
    runner = RecordingRunner(store)
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    service = PersistentAgentChatService(runner, store, telemetry=telemetry)
    try:
        async with service.workers():
            await asyncio.wait_for(store.polled.wait(), 2)
            output = telemetry.render_metrics().decode()
            assert "durable_workers_active 2.0" in output
            assert 'durable_worker_events_total{event="poll_failed"} 2.0' in output
            assert "PRIVATE" not in output
            store.polled.clear()
            store.unavailable = False
            await asyncio.wait_for(store.polled.wait(), 2)
            output = telemetry.render_metrics().decode()
            assert 'durable_worker_events_total{event="idle"} 2.0' in output
            assert not runner.entered.is_set()
        assert "durable_workers_active 0.0" in telemetry.render_metrics().decode()
        assert exporter.get_finished_spans() == ()
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_cancelled_worker_reduces_capacity_without_swallowing_cancellation() -> None:
    store = PollingStore()
    telemetry = OtelTelemetry()
    service = PersistentAgentChatService(RecordingRunner(store), store, telemetry=telemetry)
    try:
        async with service.workers():
            await asyncio.wait_for(store.polled.wait(), 2)
            task = next(
                task for task in asyncio.all_tasks()
                if task.get_name() == "durable-agent-worker-0"
            )
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert "durable_workers_active 1.0" in telemetry.render_metrics().decode()
        assert "durable_workers_active 0.0" in telemetry.render_metrics().decode()
    finally:
        await telemetry.aclose()
