from typing import Protocol, runtime_checkable
from uuid import UUID

from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    ClaimedRun,
    DurableInput,
    ExistingRun,
    FinishRunCommand,
    RunPage,
    RunView,
    SessionOwner,
    SessionPage,
    SessionView,
    StartedRun,
    TurnPage,
)
from ecommerce_agent.sessions.progress import Progress


@runtime_checkable
class DurableSessionStore(Protocol):
    async def claim_next(self) -> ClaimedRun | None: ...

    async def get_request_input(
        self, owner: SessionOwner, client_request_id: UUID
    ) -> DurableInput: ...

    async def get_request_result(
        self, owner: SessionOwner, client_request_id: UUID
    ) -> ExistingRun: ...

    async def update_claim_progress(
        self, owner: SessionOwner, client_request_id: UUID, progress: Progress, claim_token: UUID
    ) -> RunView: ...


class SessionStore(Protocol):
    async def get_request(self, owner: SessionOwner, client_request_id: UUID) -> RunView: ...

    async def cancel_request(self, owner: SessionOwner, client_request_id: UUID) -> RunView: ...

    async def update_progress(
        self, owner: SessionOwner, client_request_id: UUID, progress: Progress
    ) -> RunView: ...

    async def begin_run(self, command: BeginRunCommand) -> StartedRun | ExistingRun: ...

    async def finish_run(self, owner: SessionOwner, command: FinishRunCommand) -> RunView: ...

    async def get_session(self, owner: SessionOwner, session_id: UUID) -> SessionView: ...

    async def delete_session(self, owner: SessionOwner, session_id: UUID) -> None: ...

    async def list_sessions(
        self,
        owner: SessionOwner,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> SessionPage: ...

    async def list_turns(
        self,
        owner: SessionOwner,
        session_id: UUID,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> TurnPage: ...

    async def list_runs(
        self,
        owner: SessionOwner,
        session_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> RunPage: ...

    async def interrupt_expired_runs(self, *, limit: int = 1000) -> int: ...

    async def prune_expired_sessions(
        self, *, retention_days: int = 30, limit: int = 1000
    ) -> int: ...
