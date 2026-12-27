"""Observe fixed worker slots; retry polling, never replay a business command here."""

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from ecommerce_agent.observability.telemetry import (
    BackgroundEvent,
    BackgroundWorker,
    NoopTelemetry,
    Telemetry,
)


async def drain_worker_tasks(
    tasks: list[asyncio.Task[None]], stop: asyncio.Event, *, grace_seconds: float = 2.0
) -> None:
    """Stop new cycles first, then finish active cycles or cancel at the deadline."""
    stop.set()
    force = asyncio.Event()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + grace_seconds

    async def force_requested() -> None:
        await force.wait()

    async def finish() -> None:
        forced = asyncio.create_task(force_requested(), name="ecommerce-agent-worker-drain-cancel")
        try:
            pending = set(tasks)
            while pending and not force.is_set():
                done, _ = await asyncio.wait(
                    (*pending, forced), timeout=max(0.0, deadline - loop.time()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    break
                pending.difference_update(done)
            for task in pending:
                if not task.done() and task.cancelling() == 0:
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            forced.cancel()
            await asyncio.gather(forced, return_exceptions=True)

    owned = asyncio.create_task(finish(), name="ecommerce-agent-worker-drain")
    cancelled: asyncio.CancelledError | None = None
    while not owned.done():
        try:
            # Parent cancellation must not cancel a worker's connection/provider cleanup.
            await asyncio.wait((owned,))
        except asyncio.CancelledError as error:
            if cancelled is None:
                cancelled = error
            force.set()
    owned.result()
    if cancelled is not None:
        raise cancelled


@asynccontextmanager
async def managed_workers(
    worker: BackgroundWorker,
    operation: Callable[[], Awaitable[bool]],
    *,
    telemetry: Telemetry | None = None,
    interval: float,
    burst: int = 1,
    concurrency: int = 1,
) -> AsyncIterator[None]:
    if (
        not isinstance(worker, BackgroundWorker)
        or type(concurrency) is not int
        or not 1 <= concurrency <= 2
        or type(burst) is not int
        or not 1 <= burst <= 20
        or type(interval) not in (int, float)
        or not math.isfinite(interval)
        or not 0 < interval <= 60
    ):
        raise ValueError("Invalid background worker configuration")
    port = telemetry if telemetry is not None else NoopTelemetry()
    stop = asyncio.Event()

    async def loop(slot: int) -> None:
        port.record_background_event(worker, slot, BackgroundEvent.STARTED)
        try:
            while not stop.is_set():
                try:
                    for _ in range(burst):
                        if stop.is_set():
                            break
                        worked = await operation()
                        if type(worked) is not bool:
                            raise TypeError("Worker cycle must return a boolean")
                        port.record_background_event(worker, slot, BackgroundEvent.CYCLE_SUCCEEDED)
                        if not worked:
                            break
                except Exception:
                    # Business leases retain uncertain work; this only retries the next poll.
                    # Do not attach the exception to a span, metric or transport log.
                    port.record_background_event(worker, slot, BackgroundEvent.CYCLE_FAILED)
                if not stop.is_set():
                    with suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), interval)
        finally:
            port.record_background_event(worker, slot, BackgroundEvent.STOPPED)

    tasks: list[asyncio.Task[None]] = []
    enabled: list[int] = []
    try:
        for slot in range(concurrency):
            port.record_background_event(worker, slot, BackgroundEvent.ENABLED)
            enabled.append(slot)
            tasks.append(
                asyncio.create_task(loop(slot), name=f"commerce-{worker.value}-worker-{slot}")
            )
        yield
    finally:
        try:
            if tasks:
                await drain_worker_tasks(tasks, stop)
        finally:
            for slot in enabled:
                port.record_background_event(worker, slot, BackgroundEvent.DISABLED)
