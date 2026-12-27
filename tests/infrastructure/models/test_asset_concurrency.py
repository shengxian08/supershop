import asyncio
import threading

import pytest

from ecommerce_agent.infrastructure.media.concurrency import BoundedBlockingWork
from ecommerce_agent.media.assets import AssetError


@pytest.mark.asyncio
async def test_cancelled_caller_keeps_thread_slot_until_work_exits() -> None:
    worker = BoundedBlockingWork(1)
    started, release = threading.Event(), threading.Event()

    def blocking() -> None:
        started.set()
        assert release.wait(5)

    task = asyncio.create_task(worker.run(blocking))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(AssetError) as caught:
            await worker.run(lambda: 1)
        assert caught.value.code == "ASSET_CAPACITY_EXCEEDED"
    finally:
        release.set()
    async with asyncio.timeout(5):
        while worker._slots.locked():
            await asyncio.sleep(0.01)
    assert await worker.run(lambda: 2) == 2
