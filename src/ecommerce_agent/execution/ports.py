from typing import Protocol
from uuid import UUID

from ecommerce_agent.execution.models import StepEvent, StepPage
from ecommerce_agent.sessions.models import SessionOwner


class StepStore(Protocol):
    async def record(
        self, owner: SessionOwner, run_id: UUID, event: StepEvent, claim_token: UUID | None = None
    ) -> None: ...

    async def read(self, owner: SessionOwner, run_id: UUID, after: int = 0) -> StepPage: ...
