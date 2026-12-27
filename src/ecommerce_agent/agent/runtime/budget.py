"""Task-local shared counters. Reservations happen before awaiting external work."""

from dataclasses import dataclass, field

from ecommerce_agent.agent.models.usage import RunUsage


@dataclass(slots=True)
class RunBudget:
    model_steps: int = 0
    tool_calls: int = 0
    reserved_tokens: int = 0
    usage: RunUsage = field(default_factory=RunUsage)
