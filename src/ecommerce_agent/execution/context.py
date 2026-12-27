"""Pure request-local contract shared by application injection and runtime observers."""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from ecommerce_agent.execution.models import StepEvent

step_observer: ContextVar[Callable[[StepEvent], Awaitable[None]] | None] = ContextVar(
    "agent_steps", default=None
)
