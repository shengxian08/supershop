"""Join owned file/process work before releasing locks or deleting staging on cancellation."""

import asyncio
from collections.abc import Callable
from contextlib import suppress


async def owned_thread[**P, T](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    cancellation: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError as error:
            cancellation = error
    if cancellation is not None:
        # Retrieve a failure without exposing private worker exception chains.
        with suppress(BaseException):
            task.result()
        raise cancellation from None
    return task.result()
