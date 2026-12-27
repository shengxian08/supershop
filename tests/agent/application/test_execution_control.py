import asyncio
from uuid import UUID

import pytest

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.sessions.models import RunStatus, RunView, SessionOwner
from tests.agent.application.test_persistent_service import RecordingRunner, RecordingStore, context


@pytest.mark.asyncio
async def test_server_cancellation_interrupts_await_and_returns_terminal() -> None:
    store = RecordingStore()
    runner = RecordingRunner(store)
    runner.release = asyncio.Event()
    service = PersistentAgentChatService(runner, store)
    task = asyncio.create_task(service.chat(context=context(), message="question"))
    await runner.entered.wait()
    assert store.run is not None
    await service.cancel_request(context().actor, store.run.client_request_id)
    result = await asyncio.wait_for(task, 2)
    assert result.run.status is RunStatus.INTERRUPTED
    assert store.finishes[-1].assistant_text is None


@pytest.mark.asyncio
async def test_watcher_storage_failure_stops_execution_and_releases_run() -> None:
    from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode

    class FailedWatchStore(RecordingStore):
        async def get_request(self, owner: SessionOwner, client_request_id: UUID) -> RunView:
            raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    store = FailedWatchStore()
    runner = RecordingRunner(store)
    runner.release = asyncio.Event()
    service = PersistentAgentChatService(runner, store)
    with pytest.raises(SessionStoreError):
        await asyncio.wait_for(service.chat(context=context(), message="question"), 2)
    assert store.finishes[-1].status is RunStatus.INTERRUPTED


@pytest.mark.asyncio
async def test_internal_failure_preserves_observed_counts_and_usage() -> None:
    from ecommerce_agent.agent.models.contracts import ConversationMessage
    from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
    from ecommerce_agent.agent.models.usage import RunUsage
    from ecommerce_agent.agent.runtime.contracts import AgentRunResult
    from ecommerce_agent.agent.runtime.progress import observe
    from ecommerce_agent.sessions.models import FailureCategory
    from ecommerce_agent.sessions.progress import Progress
    from ecommerce_agent.tools.contracts import ToolContext

    usage = RunUsage(
        model_calls=2,
        reported_calls=1,
        input_tokens=100,
        output_tokens=20,
        cached_input_tokens=0,
        complete=False,
    )

    class FailedAfterProgress(RecordingRunner):
        async def run(
            self,
            *,
            run_id: UUID,
            user_message: str,
            tool_context: ToolContext,
            history: tuple[ConversationMessage, ...] = (),
            references: SessionReferences = EMPTY_REFERENCES,
            response_mode: str | None = None,
            task_mode: TaskMode | None = None,
        ) -> AgentRunResult:
            await observe(
                Progress(stage="tool", model_step_count=2, tool_call_count=1, usage=usage)
            )
            raise OSError("PRIVATE_RECORD_FAILURE")

    store = RecordingStore()
    result = await PersistentAgentChatService(FailedAfterProgress(store), store).chat(
        context=context(), message="question"
    )
    finish = store.finishes[-1]
    assert result.run.failure_category is FailureCategory.INTERNAL_ERROR
    assert (finish.model_step_count, finish.tool_call_count) == (2, 1)
    assert finish.usage == usage and finish.assistant_text is None
