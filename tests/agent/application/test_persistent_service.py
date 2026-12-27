import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from ecommerce_agent.agent.application.contracts import RequestContext
from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ConversationMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import AgentRunResult, AgentRunSuccess
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    ExistingRun,
    FailureCategory,
    FinishRunCommand,
    RunPage,
    RunStatus,
    RunView,
    SessionOwner,
    SessionPage,
    SessionStatus,
    SessionView,
    StartedRun,
    TurnPage,
)
from ecommerce_agent.sessions.progress import Progress
from ecommerce_agent.tools.contracts import ToolContext


class RecordingStore:
    run: RunView | None

    async def get_request(self, owner: SessionOwner, client_request_id: UUID) -> RunView:
        assert self.run is not None
        return self.run

    async def cancel_request(self, owner: SessionOwner, client_request_id: UUID) -> RunView:
        assert self.run is not None
        self.run = replace(self.run, cancel_requested=True, stage="cancelling")
        return self.run

    async def update_progress(
        self, owner: SessionOwner, client_request_id: UUID, progress: Progress
    ) -> RunView:
        assert self.run is not None
        self.run = replace(self.run, stage=progress.stage, usage=progress.usage)
        return self.run

    def __init__(self) -> None:
        self.begins: list[BeginRunCommand] = []
        self.finishes: list[FinishRunCommand] = []
        self.run = None
        self.existing: ExistingRun | None = None
        self.history = (("以前的问题", "以前的回答"),)
        self.finish_entered = asyncio.Event()
        self.finish_release: asyncio.Event | None = None
        self.terminal_override: RunStatus | None = None

    async def get_session(self, owner: SessionOwner, session_id: UUID) -> SessionView:
        assert self.run is not None
        return SessionView(
            session_id,
            SessionStatus.ACTIVE,
            self.run.created_at,
            self.run.updated_at,
            self.run.updated_at,
            1,
            self.history,
            False,
        )

    async def delete_session(self, owner: SessionOwner, session_id: UUID) -> None:
        raise NotImplementedError

    async def list_runs(
        self,
        owner: SessionOwner,
        session_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> RunPage:
        assert self.run is not None
        return RunPage((self.run,), False, None)

    async def interrupt_expired_runs(self, *, limit: int = 1000) -> int:
        raise NotImplementedError

    async def list_sessions(
        self,
        owner: SessionOwner,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> SessionPage:
        raise NotImplementedError

    async def list_turns(
        self,
        owner: SessionOwner,
        session_id: UUID,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> TurnPage:
        raise NotImplementedError

    async def prune_expired_sessions(self, *, retention_days: int = 30, limit: int = 1000) -> int:
        raise NotImplementedError

    async def begin_run(self, command: BeginRunCommand) -> StartedRun | ExistingRun:
        self.begins.append(command)
        if self.existing is not None:
            return self.existing
        now = datetime.now(UTC)
        self.run = RunView(
            command.proposed_run_id,
            command.session_id or uuid4(),
            command.trace_id,
            command.client_request_id,
            RunStatus.RUNNING,
            now,
            None,
            None,
            0,
            0,
            False,
            now,
            now,
        )
        return StartedRun(self.run, self.history)

    async def finish_run(self, owner: SessionOwner, command: FinishRunCommand) -> RunView:
        self.finishes.append(command)
        self.finish_entered.set()
        if self.finish_release is not None:
            await self.finish_release.wait()
        assert self.run is not None
        return replace(
            self.run,
            status=self.terminal_override or command.status,
            completed_at=datetime.now(UTC),
            failure_category=command.failure_category,
            model_step_count=command.model_step_count,
            tool_call_count=command.tool_call_count,
            retryable=command.retryable,
        )


class RecordingRunner:
    def __init__(self, store: RecordingStore) -> None:
        self.store = store
        self.calls: list[tuple[str, tuple[ConversationMessage, ...], ToolContext]] = []
        self.failure: BaseException | None = None
        self.entered = asyncio.Event()
        self.release: asyncio.Event | None = None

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
        assert len(self.store.begins) == 1
        self.calls.append((user_message, history, tool_context))
        self.entered.set()
        if self.release is not None:
            await self.release.wait()
        if self.failure is not None:
            raise self.failure
        return AgentRunSuccess(run_id=run_id, answer="最终\x00回答", model_steps=2, tool_calls=1)


def context() -> RequestContext:
    return RequestContext(uuid4(), uuid4(), ActorContext(uuid4(), uuid4(), "verified-subject"))


@pytest.mark.asyncio
async def test_explicit_sync_response_uses_current_replay_projection_after_commit() -> None:
    class RevokedProjectionStore(RecordingStore):
        async def finish_run(self, owner: SessionOwner, command: FinishRunCommand) -> RunView:
            saved = await super().finish_run(owner, command)
            self.existing = ExistingRun(saved, "当前商家权限已撤销", None)
            return saved

    store = RevokedProjectionStore()
    result = await PersistentAgentChatService(RecordingRunner(store), store).chat(
        context=context(), message="prepare", task_mode="merchant_ops"
    )
    assert result.answer == "当前商家权限已撤销"
    assert result.presentation is None


@pytest.mark.asyncio
async def test_persistent_service_reserves_then_runs_and_saves_only_completed_text() -> None:
    store = RecordingStore()
    runner = RecordingRunner(store)
    service = PersistentAgentChatService(runner, store)
    request = context()
    result = await service.chat(context=request, message="当前\x00问题")
    assert result.answer == "最终回答"
    assert result.run.status is RunStatus.SUCCEEDED
    assert result.run.run_id == request.run_id
    assert result.trace_id == request.trace_id
    assert runner.calls[0][0] == "当前问题"
    assert runner.calls[0][1] == (
        UserMessage(content="以前的问题"),
        AssistantMessage(content="以前的回答"),
    )
    assert runner.calls[0][2].actor == request.actor
    assert store.begins[0].owner.subject == "verified-subject"
    assert store.finishes[0].user_text == "当前问题"
    assert store.finishes[0].assistant_text == "最终回答"
    assert store.finishes[0].model_step_count == 2


@pytest.mark.asyncio
async def test_replayed_result_keeps_original_run_and_current_request_trace_without_model() -> None:
    store = RecordingStore()
    runner = RecordingRunner(store)
    service = PersistentAgentChatService(runner, store)
    original = await service.chat(context=context(), message="question")
    store.existing = ExistingRun(original.run, original.answer)
    second_context = context()
    replay = await service.chat(context=second_context, message="question")
    assert len(runner.calls) == 1
    assert len(store.finishes) == 1
    assert replay.replayed is True
    assert replay.run.run_id == original.run.run_id
    assert replay.trace_id == second_context.trace_id


@pytest.mark.asyncio
async def test_unexpected_runtime_failure_is_persisted_as_failure_without_private_text() -> None:
    store = RecordingStore()
    runner = RecordingRunner(store)
    runner.failure = RuntimeError("private-external-error")
    result = await PersistentAgentChatService(runner, store).chat(
        context=context(), message="private"
    )
    assert result.run.status is RunStatus.FAILED
    assert result.run.failure_category is FailureCategory.INTERNAL_ERROR
    assert store.finishes[0].user_text is None
    assert store.finishes[0].assistant_text is None
    assert "private" not in str(result)


@pytest.mark.asyncio
async def test_cancellation_finishes_interrupted_run_even_with_repeated_cancel() -> None:
    store = RecordingStore()
    runner = RecordingRunner(store)
    runner.release = asyncio.Event()
    store.finish_release = asyncio.Event()
    service = PersistentAgentChatService(runner, store)
    task = asyncio.create_task(service.chat(context=context(), message="private"))
    await runner.entered.wait()
    task.cancel()
    await store.finish_entered.wait()
    task.cancel()
    store.finish_release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(store.finishes) == 1
    assert store.finishes[0].status is RunStatus.INTERRUPTED
    assert store.finishes[0].failure_category is FailureCategory.INTERRUPTED
    assert store.finishes[0].user_text is None


@pytest.mark.asyncio
async def test_expired_finish_never_returns_unpersisted_answer_as_success() -> None:
    store = RecordingStore()
    store.terminal_override = RunStatus.INTERRUPTED
    result = await PersistentAgentChatService(RecordingRunner(store), store).chat(
        context=context(),
        message="question",
    )
    assert result.run.status is RunStatus.INTERRUPTED
    assert result.answer is None
