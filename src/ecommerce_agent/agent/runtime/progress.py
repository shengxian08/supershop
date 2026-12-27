"""Request-local observation mechanism, independent of safe progress data contracts."""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from ecommerce_agent.sessions.progress import Progress

observer: ContextVar[Callable[[Progress], Awaitable[None]] | None] = ContextVar(
    "agent_progress", default=None
)


async def observe(progress: Progress) -> None:
    callback = observer.get()
    if callback is not None:
        await callback(progress)
