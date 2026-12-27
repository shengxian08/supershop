import asyncio
from collections.abc import Callable
from functools import partial

from ecommerce_agent.media.assets import AssetError


class BoundedBlockingWork:
    """Cancellation does not free a slot until the underlying thread actually exits."""

    def __init__(self, limit: int = 2) -> None:
        self._slots = asyncio.Semaphore(limit)

    async def run[**P, T](self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        if self._slots.locked():
            raise AssetError("ASSET_CAPACITY_EXCEEDED")
        await self._slots.acquire()
        task = asyncio.create_task(asyncio.to_thread(partial(function, *args, **kwargs)))

        def finished(done: asyncio.Task[T]) -> None:
            self._slots.release()
            if not done.cancelled():
                done.exception()  # Retrieve late failures even after caller cancellation.

        task.add_done_callback(finished)
        return await asyncio.shield(task)
