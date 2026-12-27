from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ActorContext:
    """Server-owned identity scope for one application request."""

    tenant_id: UUID
    customer_id: UUID
    subject: str | None = None
