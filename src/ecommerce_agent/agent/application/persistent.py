import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from ecommerce_agent.agent.application.contracts import (
    InteractionOptions,
    ReasoningOptions,
    RecommendationMemoryOptions,
    RequestContext,
)
from ecommerce_agent.agent.application.persistent_contracts import (
    ConversationInputError,
    ConversationRunner,
    LegacyConversationRunner,
    PersistentChatResult,
    WorkflowReader,
)
from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ConversationMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.tasks import TaskMode, TaskOptions
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.agent.runtime.progress import observer
from ecommerce_agent.commerce.agent_workflows import WorkflowError
from ecommerce_agent.execution.context import step_observer
from ecommerce_agent.execution.models import StepEvent
from ecommerce_agent.execution.ports import StepStore
from ecommerce_agent.execution.trace import TraceCapture, traced
from ecommerce_agent.observability.background import drain_worker_tasks
from ecommerce_agent.observability.telemetry import (
    NoopTelemetry,
    SpanMetadata,
    SpanName,
    Telemetry,
    WorkerEvent,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.content import clean_conversation_text
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    ClaimedRun,
    DurableInput,
    ExistingRun,
    FailureCategory,
    FinishRunCommand,
    RunPage,
    RunStatus,
    RunView,
    SessionOwner,
    SessionPage,
    SessionView,
    StartedRun,
    TurnPage,
)
from ecommerce_agent.sessions.ports import DurableSessionStore, SessionStore
from ecommerce_agent.sessions.progress import Progress
from ecommerce_agent.tools.contracts import ToolContext


def _request_fingerprint(
    message: str,
    session_id: UUID | None,
    response_mode: ResponseMode | None,
    task_mode: TaskMode | None = None,
    ui_context: UiContext | None = None,
    reasoning_effort: ReasoningEffort | None = None,
) -> str:
    # Keep the legacy digest for clients which do not send a preference.
    fields: dict[str, object] = {
        "message": message, "session_id": str(session_id) if session_id else None,
    }
    if response_mode is not None:
        fields["response_mode"] = response_mode
    if task_mode is not None:
        fields["task_mode"] = task_mode
    if reasoning_effort is not None:
        fields["reasoning_effort"] = reasoning_effort
    if ui_context is not None:
        snapshot = ui_context.model_dump(mode="json")
        # False keeps the original candidate semantics and must retain the
        # persisted digest of requests made before this optional flag existed.
        if snapshot.get("candidates_prefix") is False:
            snapshot.pop("candidates_prefix")
        fields["ui_context"] = snapshot
    return hashlib.sha256(
        json.dumps(
            fields,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


class PersistentAgentChatService:
    def __init__(
        self,
        runner: ConversationRunner | LegacyConversationRunner,
        store: SessionStore,
        *,
        telemetry: Telemetry | None = None,
        require_verified_subject: bool = False,
        step_store: StepStore | None = None,
        auto_task_routing: bool = False,
        workflow_reader: WorkflowReader | None = None,
    ) -> None:
        self._step_store = step_store
        self._runner = runner
        self._store = store
        self._telemetry = telemetry if telemetry is not None else NoopTelemetry()
        self._require_verified_subject = require_verified_subject
        self._auto_task_routing = auto_task_routing
        self._workflow_reader = workflow_reader
        self._trace_journal: TraceCapture | None = None

    def enable_code_trace(self, journal: TraceCapture) -> None:
        self._trace_journal = journal

    def _durable_store(self) -> DurableSessionStore:
        if not isinstance(self._store, DurableSessionStore):
            raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
        return self._store

    @traced("sessions", "持久服务受理请求", inputs=("message", "client_request_id", "session_id"))
    async def submit(
        self,
        *,
        context: RequestContext,
        message: str,
        client_request_id: UUID,
        session_id: UUID | None = None,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> RunView:
        self._durable_store()
        try:
            cleaned = clean_conversation_text(message, role="user")
        except ValueError:
            raise ConversationInputError() from None
        fingerprint = _request_fingerprint(
            cleaned, session_id, response_mode, task_mode, ui_context,
            reasoning_effort=reasoning_effort,
        )
        result = await self._begin(
            BeginRunCommand(
                self._owner(context.actor),
                context.run_id,
                context.trace_id,
                client_request_id,
                session_id,
                fingerprint,
                cleaned,
                response_mode=response_mode,
                task_mode=task_mode,
                auto_task_mode=self._auto_task_routing and task_mode is None,
                routing_message=cleaned,
                ui_context=ui_context,
                reasoning_effort=reasoning_effort,
            )
        )
        return result.run

    async def get_input(self, actor: ActorContext, client_request_id: UUID) -> DurableInput:
        return await self._durable_store().get_request_input(self._owner(actor), client_request_id)

    async def get_result(
        self, actor: ActorContext, client_request_id: UUID, trace_id: UUID
    ) -> PersistentChatResult:
        result = await self._durable_store().get_request_result(
            self._owner(actor), client_request_id
        )
        return PersistentChatResult(
            result.run, result.answer, result.run.trace_id, True, result.presentation
        )

    async def work_once(self) -> bool:
        """One bounded claim; never restart a claimed job after loss of execution."""
        durable = self._durable_store()
        try:
            await self._store.interrupt_expired_runs(limit=32)
            claim = await durable.claim_next()
        except Exception:
            self._telemetry.record_worker_event(WorkerEvent.POLL_FAILED)
            raise
        if claim is None:
            self._telemetry.record_worker_event(WorkerEvent.IDLE)
            return False
        if self._trace_journal is not None:
            scope = self._trace_journal.capture(claim.owner, claim.started.run.client_request_id)
            async with scope:
                return await self._run_claim(claim)
        return await self._run_claim(claim)

    @traced("worker", "Worker 执行已领取任务")
    async def _run_claim(self, claim: ClaimedRun) -> bool:
        self._telemetry.record_worker_event(WorkerEvent.CLAIMED)
        context = RequestContext(
            claim.started.run.trace_id,
            claim.started.run.run_id,
            ActorContext(claim.owner.tenant_id, claim.owner.customer_id, claim.owner.subject),
        )
        metadata = SpanMetadata(
            trace_id=context.trace_id,
            run_id=context.run_id,
            session_id=claim.started.run.session_id,
        )
        with (
            self._telemetry.span(SpanName.AGENT_SESSION, metadata),
            self._telemetry.span(SpanName.AGENT_RUN, metadata) as run_span,
        ):
            try:
                remaining = max(0.0, (claim.deadline - datetime.now(UTC)).total_seconds())
                async with asyncio.timeout(remaining):
                    finish = await self._controlled_execute(
                        claim.owner,
                        claim.started,
                        context,
                        claim.message,
                        claim.claim_token,
                        response_mode=claim.response_mode,
                        task_mode=claim.task_mode,
                        ui_context=claim.ui_context,
                        reasoning_effort=claim.reasoning_effort,
                    )
                    stored = await self._finish(
                        claim.owner, replace(finish, claim_token=claim.claim_token)
                    )
                if stored.status is not RunStatus.SUCCEEDED:
                    run_span.set_metadata(
                        SpanMetadata(
                            status="interrupted"
                            if stored.status is RunStatus.INTERRUPTED
                            else "error",
                            failure_category=stored.failure_category.value
                            if stored.failure_category
                            else "INTERNAL_ERROR",
                            retryable=stored.retryable,
                        )
                    )
            except (asyncio.CancelledError, Exception) as error:
                if not isinstance(error, asyncio.CancelledError):
                    self._telemetry.record_worker_event(WorkerEvent.EXECUTION_FAILED)
                run_span.set_metadata(
                    SpanMetadata(
                        status="interrupted", failure_category="INTERRUPTED", retryable=False
                    )
                )
                await self._finish_cancelled(
                    claim.owner, claim.started.run.run_id, claim.claim_token
                )
                raise
        self._telemetry.record_worker_event(WorkerEvent.COMPLETED)
        return True

    @asynccontextmanager
    async def workers(self) -> AsyncIterator[None]:
        """Two fixed worker slots, one 500ms idle poll per slot, 32-row recovery batches."""
        self._durable_store()
        stop = asyncio.Event()

        async def loop() -> None:
            self._telemetry.record_worker_event(WorkerEvent.STARTED)
            try:
                while not stop.is_set():
                    worked = False
                    with suppress(Exception):
                        worked = await self.work_once()
                    if not worked and not stop.is_set():
                        with suppress(TimeoutError):
                            await asyncio.wait_for(stop.wait(), 0.5)
            finally:
                self._telemetry.record_worker_event(WorkerEvent.STOPPED)

        tasks = [
            asyncio.create_task(loop(), name=f"durable-agent-worker-{index}") for index in range(2)
        ]
        try:
            yield
        finally:
            await drain_worker_tasks(tasks, stop)

    def _owner(self, actor: ActorContext) -> SessionOwner:
        subject = actor.subject
        if subject is None:
            if self._require_verified_subject:
                raise SessionStoreError(SessionStoreErrorCode.ACTOR_NOT_PROVISIONED)
            subject = f"development:{actor.customer_id}"
        return SessionOwner(actor.tenant_id, actor.customer_id, subject)

    async def chat(
        self,
        *,
        context: RequestContext,
        message: str,
        session_id: UUID | None = None,
        client_request_id: UUID | None = None,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> PersistentChatResult:
        cleaned: str | None = None
        with suppress(ValueError):
            cleaned = clean_conversation_text(message, role="user")
        if cleaned is None:
            raise ConversationInputError()
        owner = self._owner(context.actor)
        fingerprint = _request_fingerprint(
            cleaned, session_id, response_mode, task_mode, ui_context,
            reasoning_effort=reasoning_effort,
        )
        command = BeginRunCommand(
            owner,
            context.run_id,
            context.trace_id,
            client_request_id or uuid4(),
            session_id,
            fingerprint,
            response_mode=response_mode,
            task_mode=task_mode,
            auto_task_mode=self._auto_task_routing and task_mode is None,
            routing_message=cleaned,
            ui_context=ui_context,
            reasoning_effort=reasoning_effort,
        )
        with self._telemetry.span(
            SpanName.AGENT_SESSION,
            SpanMetadata(
                trace_id=context.trace_id,
                session_id=session_id,
            ),
        ) as session_span:
            started = await self._begin(command)
            session_span.set_metadata(SpanMetadata(session_id=started.run.session_id))
            if isinstance(started, ExistingRun):
                if started.run.status is RunStatus.SUCCEEDED and started.answer is None:
                    raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
                return PersistentChatResult(
                    started.run, started.answer, context.trace_id, True, started.presentation
                )
            with self._telemetry.span(
                SpanName.AGENT_RUN,
                SpanMetadata(
                    trace_id=context.trace_id,
                    run_id=started.run.run_id,
                    session_id=started.run.session_id,
                ),
            ) as run_span:
                try:
                    finish = await self._controlled_execute(
                        owner,
                        started,
                        context,
                        cleaned,
                        response_mode=response_mode,
                        task_mode=task_mode,
                        ui_context=ui_context,
                        reasoning_effort=reasoning_effort,
                    )
                    stored = await self._finish(owner, finish)
                except SessionStoreError:
                    await self._finish_cancelled(owner, started.run.run_id)
                    raise
                except asyncio.CancelledError:
                    await self._finish_cancelled(owner, started.run.run_id)
                    raise
                if stored.status is not RunStatus.SUCCEEDED:
                    run_span.set_metadata(
                        SpanMetadata(
                            status="interrupted"
                            if stored.status is RunStatus.INTERRUPTED
                            else "error",
                            failure_category=(
                                stored.failure_category.value
                                if stored.failure_category
                                else "INTERNAL_ERROR"
                            ),
                            retryable=stored.retryable,
                        )
                    )
                if stored.status is RunStatus.SUCCEEDED and (
                    task_mode is not None or started.task_mode is not None
                ):
                    # Reuse the current authorized replay projection after commit.
                    current = await self._begin(command)
                    if not isinstance(current, ExistingRun) or current.run.run_id != stored.run_id:
                        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
                    return PersistentChatResult(
                        run=current.run,
                        answer=current.answer,
                        presentation=current.presentation,
                        trace_id=context.trace_id,
                    )
                return PersistentChatResult(
                    run=stored,
                    answer=finish.assistant_text if stored.status is RunStatus.SUCCEEDED else None,
                    presentation=(
                        finish.presentation if stored.status is RunStatus.SUCCEEDED else None
                    ),
                    trace_id=context.trace_id,
                )

    async def get_request(self, actor: ActorContext, client_request_id: UUID) -> RunView:
        return await self._store.get_request(self._owner(actor), client_request_id)

    async def cancel_request(self, actor: ActorContext, client_request_id: UUID) -> RunView:
        return await self._store.cancel_request(self._owner(actor), client_request_id)

    async def _controlled_execute(
        self,
        owner: SessionOwner,
        started: StartedRun,
        context: RequestContext,
        message: str,
        claim_token: UUID | None = None,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> FinishRunCommand:
        last: Progress | None = None

        async def report(progress: Progress) -> None:
            nonlocal last
            last = progress
            row = await (
                self._store.update_progress(owner, started.run.client_request_id, progress)
                if claim_token is None
                else self._durable_store().update_claim_progress(
                    owner, started.run.client_request_id, progress, claim_token
                )
            )
            if row.cancel_requested or row.status is not RunStatus.RUNNING:
                raise asyncio.CancelledError

        async def record_step(event: StepEvent) -> None:
            if self._step_store is not None:
                await self._step_store.record(owner, started.run.run_id, event, claim_token)

        async def execute() -> FinishRunCommand:
            token = observer.set(report)
            step_token = step_observer.set(record_step if self._step_store is not None else None)
            try:
                result = await self._execute(
                    started, context, message, response_mode, task_mode, ui_context,
                    reasoning_effort=reasoning_effort,
                )
                if last is not None:
                    if result.failure_category is FailureCategory.INTERNAL_ERROR:
                        result = replace(
                            result,
                            model_step_count=last.model_step_count,
                            tool_call_count=last.tool_call_count,
                            usage=last.usage,
                        )
                    await report(last.model_copy(update={"stage": "finalizing", "tool_name": None}))
                return result
            finally:
                step_observer.reset(step_token)
                observer.reset(token)

        async def watch() -> None:
            while True:
                await asyncio.sleep(0.2)
                row = await self._store.get_request(owner, started.run.client_request_id)
                if row.cancel_requested or row.status is not RunStatus.RUNNING:
                    return

        execution = asyncio.create_task(execute(), name="agent-execution")
        watcher = asyncio.create_task(watch(), name="agent-cancellation-watch")
        try:
            done, _ = await asyncio.wait((execution, watcher), return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                # Storage failure is fail-closed: stop spending before propagating.
                watcher.result()
                execution.cancel()
                with suppress(asyncio.CancelledError):
                    await execution
                return FinishRunCommand(
                    started.run.run_id,
                    RunStatus.INTERRUPTED,
                    last.model_step_count if last else 0,
                    last.tool_call_count if last else 0,
                    FailureCategory.INTERRUPTED,
                    usage=last.usage if last else None,
                )
            try:
                return execution.result()
            except asyncio.CancelledError:
                return FinishRunCommand(
                    started.run.run_id,
                    RunStatus.INTERRUPTED,
                    last.model_step_count if last else 0,
                    last.tool_call_count if last else 0,
                    FailureCategory.INTERRUPTED,
                    usage=last.usage if last else None,
                )
        finally:
            execution.cancel()
            watcher.cancel()
            await asyncio.gather(execution, watcher, return_exceptions=True)

    async def _execute(
        self,
        started: StartedRun,
        context: RequestContext,
        message: str,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> FinishRunCommand:
        history: tuple[ConversationMessage, ...] = tuple(
            item
            for user, assistant in started.history
            for item in (UserMessage(content=user), AssistantMessage(content=assistant))
        )
        effective_task = task_mode if task_mode is not None else started.task_mode
        task_options: TaskOptions = {"task_mode": effective_task} if effective_task else {}
        page = ui_context if ui_context is not None else started.ui_context
        workflow = started.workflow
        interaction_options: InteractionOptions = {}
        effective_effort = (
            reasoning_effort if reasoning_effort is not None else started.reasoning_effort
        )
        reasoning_options: ReasoningOptions = {}
        memory_options: RecommendationMemoryOptions = {}
        if started.recommendation_history:
            memory_options["recommendation_history"] = started.recommendation_history
        if started.previous_recommendation is not None:
            memory_options["previous_recommendation"] = started.previous_recommendation
        if effective_effort is not None:
            reasoning_options["reasoning_effort"] = effective_effort
        try:
            if page is not None:
                interaction_options["ui_context"] = page
                if page.workflow_id is not None and (
                    workflow is None or workflow.id != page.workflow_id
                ):
                    return FinishRunCommand(
                        started.run.run_id, RunStatus.FAILED, 0, 0,
                        FailureCategory.TASK_ACCESS_DENIED,
                    )
            if workflow is not None:
                workflow_id = workflow.id
                if not started.workflow_goal:
                    return FinishRunCommand(
                        started.run.run_id, RunStatus.FAILED, 0, 0,
                        FailureCategory.TASK_ACCESS_DENIED,
                    )
                if self._workflow_reader is not None:
                    workflow = await self._workflow_reader.get(context.actor, workflow_id)
                if workflow.id != workflow_id:
                    return FinishRunCommand(
                        started.run.run_id, RunStatus.FAILED, 0, 0,
                        FailureCategory.TASK_ACCESS_DENIED,
                    )
                interaction_options["workflow"] = workflow
                interaction_options["workflow_goal"] = started.workflow_goal
            result = await cast(ConversationRunner, self._runner).run(
                run_id=started.run.run_id,
                user_message=message,
                response_mode=response_mode,
                **task_options,
                **interaction_options,
                **reasoning_options,
                **memory_options,
                history=history,
                references=started.references,
                tool_context=ToolContext(context.actor, context.trace_id, started.run.run_id),
            )
        except WorkflowError as error:
            return FinishRunCommand(
                started.run.run_id, RunStatus.FAILED, 0, 0,
                FailureCategory.INTERNAL_ERROR
                if error.code == "WORKFLOW_STORAGE_UNAVAILABLE"
                else FailureCategory.TASK_ACCESS_DENIED,
            )
        except Exception:
            return FinishRunCommand(
                started.run.run_id,
                RunStatus.FAILED,
                0,
                0,
                FailureCategory.INTERNAL_ERROR,
                workflow=workflow,
            )
        if isinstance(result, AgentRunFailure):
            return FinishRunCommand(
                started.run.run_id,
                RunStatus.FAILED,
                result.model_steps,
                result.tool_calls,
                FailureCategory(result.error.code),
                result.error.retryable,
                usage=result.usage,
                workflow=getattr(result, "workflow", None),
            )
        if not isinstance(result, AgentRunSuccess):
            return FinishRunCommand(
                started.run.run_id,
                RunStatus.FAILED,
                0,
                0,
                FailureCategory.INTERNAL_ERROR,
                workflow=workflow,
            )
        answer: str | None = None
        with suppress(ValueError):
            answer = clean_conversation_text(result.answer, role="assistant")
        if answer is None:
            return FinishRunCommand(
                started.run.run_id,
                RunStatus.FAILED,
                result.model_steps,
                result.tool_calls,
                FailureCategory.INVALID_MODEL_RESPONSE,
                usage=result.usage,
                workflow=getattr(result, "workflow", None),
            )
        return FinishRunCommand(
            started.run.run_id,
            RunStatus.SUCCEEDED,
            result.model_steps,
            result.tool_calls,
            user_text=message,
            assistant_text=answer,
            presentation=result.presentation,
            usage=result.usage,
            workflow=getattr(result, "workflow", None),
        )

    async def _begin(self, command: BeginRunCommand) -> StartedRun | ExistingRun:
        with self._telemetry.span(
            SpanName.DATABASE_PERSISTENCE,
            SpanMetadata(
                run_id=command.proposed_run_id,
                session_id=command.session_id,
            ),
        ) as span:
            try:
                result = await self._store.begin_run(command)
            except SessionStoreError as error:
                span.set_metadata(SpanMetadata(status="error", failure_category=error.code.value))
                raise
            span.set_metadata(
                SpanMetadata(run_id=result.run.run_id, session_id=result.run.session_id)
            )
            return result

    @traced("sessions", "保存运行终态")
    async def _finish(self, owner: SessionOwner, command: FinishRunCommand) -> RunView:
        with self._telemetry.span(
            SpanName.DATABASE_PERSISTENCE,
            SpanMetadata(
                run_id=command.run_id,
            ),
        ) as span:
            try:
                result = await self._store.finish_run(owner, command)
            except SessionStoreError as error:
                span.set_metadata(SpanMetadata(status="error", failure_category=error.code.value))
                raise
            return result

    async def _finish_cancelled(
        self, owner: SessionOwner, run_id: UUID, claim_token: UUID | None = None
    ) -> None:
        async def finish() -> None:
            with suppress(Exception):
                async with asyncio.timeout(3.0):
                    await self._finish(
                        owner,
                        FinishRunCommand(
                            run_id,
                            RunStatus.INTERRUPTED,
                            0,
                            0,
                            FailureCategory.INTERRUPTED,
                            claim_token=claim_token,
                        ),
                    )

        task = asyncio.create_task(finish(), name="ecommerce-agent-interrupted-run-cleanup")
        while not task.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait((task,))
        task.result()

    async def get_session(self, actor: ActorContext, session_id: UUID) -> SessionView:
        with self._telemetry.span(
            SpanName.DATABASE_PERSISTENCE, SpanMetadata(session_id=session_id)
        ):
            return await self._store.get_session(self._owner(actor), session_id)

    async def delete_session(self, actor: ActorContext, session_id: UUID) -> None:
        with self._telemetry.span(
            SpanName.DATABASE_PERSISTENCE, SpanMetadata(session_id=session_id)
        ):
            await self._store.delete_session(self._owner(actor), session_id)

    async def list_runs(
        self,
        actor: ActorContext,
        session_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> RunPage:
        with self._telemetry.span(
            SpanName.DATABASE_PERSISTENCE, SpanMetadata(session_id=session_id)
        ):
            return await self._store.list_runs(
                self._owner(actor), session_id, limit=limit, offset=offset
            )

    async def list_sessions(
        self,
        actor: ActorContext,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> SessionPage:
        with self._telemetry.span(SpanName.DATABASE_PERSISTENCE, SpanMetadata()):
            return await self._store.list_sessions(self._owner(actor), limit=limit, cursor=cursor)

    async def list_turns(
        self,
        actor: ActorContext,
        session_id: UUID,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> TurnPage:
        with self._telemetry.span(
            SpanName.DATABASE_PERSISTENCE, SpanMetadata(session_id=session_id)
        ):
            return await self._store.list_turns(
                self._owner(actor),
                session_id,
                limit=limit,
                cursor=cursor,
            )
