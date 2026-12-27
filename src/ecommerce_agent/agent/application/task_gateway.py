"""Transport-independent access to the executor's task-scoped capabilities."""

from typing import Protocol
from uuid import UUID

from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolExecutionResult,
)


class TaskToolGateway(Protocol):
    def definitions(self, context: ToolContext | None = None) -> tuple[ToolDefinition, ...]: ...
    async def task_access_allowed(self, context: ToolContext) -> bool: ...
    async def proposal_source_allowed(self, context: ToolContext, run_id: UUID) -> bool: ...
    async def execute(
        self, request: ToolCallRequest, context: ToolContext, *, model_step: int | None = None
    ) -> ToolExecutionResult: ...
