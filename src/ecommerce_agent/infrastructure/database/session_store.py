from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import and_, exists, func, literal, or_, select, text, tuple_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.commerce.agent_workflows import merchant_access_allowed
from ecommerce_agent.execution.trace import traced
from ecommerce_agent.infrastructure.database.agent_workflows import restore_legacy_dispatch
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    AgentRunUsageArchiveRow,
    AgentSessionRow,
    CatalogMembershipRow,
    ConversationTurnRow,
    CustomerRow,
)
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.content import clean_conversation_text, recent_completed_pairs
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    ClaimedRun,
    CompletedTurn,
    DurableInput,
    ExistingRun,
    FailureCategory,
    FinishRunCommand,
    RunPage,
    RunStatus,
    RunView,
    SessionOwner,
    SessionPage,
    SessionStatus,
    SessionSummary,
    SessionView,
    StartedRun,
    TurnPage,
)
from ecommerce_agent.sessions.pagination import (
    MAX_PAGE_TEXT_BYTES,
    decode_session_cursor,
    decode_turn_cursor,
    encode_session_cursor,
    encode_turn_cursor,
    validate_page_limit,
)
from ecommerce_agent.sessions.progress import Progress, SafeToolName, Stage
from ecommerce_agent.sessions.recommendation_memory import recover_recommendation
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.sessions.task_routing import continues_workflow, resolve_context_task_mode

_MAX_RUNS_PER_SESSION = 1_000
_MAX_MAINTENANCE_LIMIT = 1_000
_REVOKED_TASK_ANSWER = "当前商家权限不足、历史商家任务内容不可读取。"


class PostgresSessionStore:
    """PostgreSQL-backed completed-turn storage using short, caller-owned transactions."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        run_timeout_seconds: float,
        write_grace_seconds: float = 5.0,
        limits: ResourceLimits | None = None,
        transaction_timeout_seconds: float = 5.0,
    ) -> None:
        if (
            isinstance(run_timeout_seconds, bool)
            or not isinstance(run_timeout_seconds, (int, float))
            or run_timeout_seconds <= 0
            or not isfinite(float(run_timeout_seconds))
            or isinstance(write_grace_seconds, bool)
            or not isinstance(write_grace_seconds, (int, float))
            or write_grace_seconds < 0
            or not isfinite(float(write_grace_seconds))
            or isinstance(transaction_timeout_seconds, bool)
            or not isinstance(transaction_timeout_seconds, (int, float))
            or transaction_timeout_seconds <= 0
            or not isfinite(float(transaction_timeout_seconds))
        ):
            raise ValueError("Invalid session store options")
        self._limits = limits if limits is not None else ResourceLimits()
        self._session_factory = session_factory
        self._execution_window = timedelta(
            seconds=float(run_timeout_seconds) + float(write_grace_seconds)
        )
        self._transaction_timeout_milliseconds = int(float(transaction_timeout_seconds) * 1_000)
        if self._transaction_timeout_milliseconds < 1:
            raise ValueError("Invalid session store options")

    @traced("db", "数据库持久化请求与运行")
    async def begin_run(self, command: BeginRunCommand) -> StartedRun | ExistingRun:
        integrity_race = False
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                await database_session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:tenant, 0))"),
                    {"tenant": str(command.owner.tenant_id)},
                )
                now = await self._database_now(database_session)
                source_session_id = await self._dispatch_source_session(database_session, command)
                existing = await self._find_client_request(database_session, command)
                if existing is not None:
                    if existing.status == RunStatus.RUNNING.value and self._expired(existing, now):
                        session_row = await database_session.scalar(
                            select(AgentSessionRow)
                            .where(
                                AgentSessionRow.tenant_id == command.owner.tenant_id,
                                AgentSessionRow.id == existing.session_id,
                                AgentSessionRow.customer_id == command.owner.customer_id,
                                AgentSessionRow.actor_subject == command.owner.subject,
                            )
                            .with_for_update()
                        )
                        refreshed = await database_session.scalar(
                            select(AgentRunRow)
                            .where(
                                AgentRunRow.tenant_id == command.owner.tenant_id,
                                AgentRunRow.id == existing.id,
                            )
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                        now = await self._database_now(database_session)
                        if (
                            session_row is not None
                            and refreshed is not None
                            and refreshed.status == RunStatus.RUNNING.value
                            and self._expired(refreshed, now)
                        ):
                            self._mark_interrupted(refreshed, now)
                            session_row.updated_at = now
                            session_row.last_activity_at = now
                            existing = refreshed
                    return await self._existing_result(database_session, existing, command)

                if not await self._owner_is_provisioned(database_session, command.owner):
                    raise SessionStoreError(SessionStoreErrorCode.ACTOR_NOT_PROVISIONED)

                session_row = await self._lock_or_create_session(
                    database_session,
                    replace(command, session_id=source_session_id)
                    if source_session_id else command,
                    now,
                )
                # This timestamp is deliberately read after the Session row lock.
                # A waiter must not receive a deadline calculated before it acquired work.
                now = await self._database_now(database_session)
                existing_after_lock = await self._find_client_request(database_session, command)
                if existing_after_lock is not None:
                    return await self._existing_result(
                        database_session, existing_after_lock, command
                    )
                if session_row.status != SessionStatus.ACTIVE.value:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_CLOSED)
                if session_row.version >= _MAX_RUNS_PER_SESSION:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_LIMIT_REACHED)

                running = await self._running_run(database_session, command.owner, session_row.id)
                if running is not None:
                    if self._expired(running, now):
                        self._mark_interrupted(running, now)
                    else:
                        raise SessionStoreError(SessionStoreErrorCode.SESSION_BUSY)

                previous = await database_session.scalar(select(AgentRunRow).where(
                    AgentRunRow.tenant_id == command.owner.tenant_id,
                    AgentRunRow.session_id == session_row.id,
                    AgentRunRow.customer_id == command.owner.customer_id,
                    AgentRunRow.actor_subject == command.owner.subject,
                    AgentRunRow.status != "running",
                ).order_by(AgentRunRow.session_version.desc()).limit(1))
                routing_message = command.routing_message or command.durable_message or ""
                inherited_id = None
                if (command.ui_context is None or command.ui_context.workflow_id is None) and (
                    previous is not None and previous.workflow_plan is not None
                ):
                    candidate = WorkflowPlan.model_validate(previous.workflow_plan)
                    if continues_workflow(routing_message, candidate, command.ui_context):
                        inherited_id = candidate.id
                workflow, workflow_goal = await self._continued_workflow(
                    database_session, command.owner, command.ui_context, workflow_id=inherited_id,
                )
                await self._admit(database_session, command.owner, now)
                session_row.version += 1
                session_row.updated_at = now
                session_row.last_activity_at = now
                references = await self._authorized_references(
                    database_session, command.owner, session_row.references
                )
                effective_task = (
                    resolve_context_task_mode(
                        routing_message,
                        workflow.task_mode if workflow else references.selected_task,
                        ui_context=command.ui_context,
                        previous_message=previous.durable_message if previous else None,
                    ) or (workflow.task_mode if workflow else None)
                    if command.auto_task_mode and command.task_mode is None
                    else command.task_mode
                )
                if (workflow is not None and workflow.task_mode == "merchant_ops"
                        and any(step.kind == "dispatch" for step in workflow.steps)):
                    effective_task = "merchant_ops"
                run = AgentRunRow(
                    tenant_id=command.owner.tenant_id,
                    id=command.proposed_run_id,
                    session_id=session_row.id,
                    customer_id=command.owner.customer_id,
                    actor_subject=command.owner.subject,
                    trace_id=command.trace_id,
                    client_request_id=command.client_request_id,
                    request_fingerprint=command.request_fingerprint,
                    response_mode=command.response_mode,
                    reasoning_effort=command.reasoning_effort,
                    task_mode=effective_task,
                    auto_task_mode=command.auto_task_mode and command.task_mode is None,
                    ui_context=(
                        command.ui_context.model_dump(mode="json")
                        if command.ui_context is not None else None
                    ),
                    workflow_plan=(
                        workflow.model_dump(mode="json") if workflow is not None else None
                    ),
                    durable_message=(
                        clean_conversation_text(command.durable_message, role="user")
                        if command.durable_message is not None
                        else None
                    ),
                    claim_token=None,
                    status=RunStatus.RUNNING.value,
                    session_version=session_row.version,
                    started_at=now,
                    completed_at=None,
                    execution_deadline_at=now
                    + (
                        timedelta(hours=24)
                        if command.durable_message is not None
                        else self._execution_window
                    ),
                    failure_category=None,
                    model_step_count=0,
                    tool_call_count=0,
                    retryable=False,
                    stage="queued",
                    progress_sequence=0,
                    cancel_requested=False,
                    reserved_tokens=self._limits.reservation_tokens,
                    charged_tokens=self._limits.reservation_tokens,
                    created_at=now,
                    updated_at=now,
                )
                database_session.add(run)
                history, _ = await self._completed_history(
                    database_session, command.owner, session_row.id
                )
                previous_recommendation, recommendation_history = await self._recommendation_memory(
                    database_session, command.owner, session_row.id,
                    source_run_id=references.recommendation_source_run_id,
                )
                references = self._bind_recommendation_source(references, previous_recommendation)
                return StartedRun(
                    run=self._run_view(run),
                    history=history,
                    references=references,
                    task_mode=effective_task,
                    ui_context=command.ui_context,
                    workflow=workflow,
                    workflow_goal=workflow_goal,
                    reasoning_effort=command.reasoning_effort,
                    previous_recommendation=previous_recommendation,
                    recommendation_history=recommendation_history,
                )
        except IntegrityError:
            integrity_race = True
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError):
            pass
        if integrity_race:
            return await self._resolve_begin_race(command)
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    @traced("db", "事务提交运行结果与展示快照")
    async def finish_run(self, owner: SessionOwner, command: FinishRunCommand) -> RunView:
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                preliminary_run = await database_session.scalar(
                    select(AgentRunRow).where(
                        AgentRunRow.tenant_id == owner.tenant_id,
                        AgentRunRow.id == command.run_id,
                        AgentRunRow.customer_id == owner.customer_id,
                        AgentRunRow.actor_subject == owner.subject,
                    )
                )
                if preliminary_run is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                session_row = await database_session.scalar(
                    select(AgentSessionRow)
                    .where(
                        AgentSessionRow.tenant_id == owner.tenant_id,
                        AgentSessionRow.id == preliminary_run.session_id,
                        AgentSessionRow.customer_id == owner.customer_id,
                        AgentSessionRow.actor_subject == owner.subject,
                    )
                    .with_for_update()
                )
                if session_row is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                run = await database_session.scalar(
                    select(AgentRunRow)
                    .where(
                        AgentRunRow.tenant_id == owner.tenant_id,
                        AgentRunRow.id == command.run_id,
                        AgentRunRow.session_id == session_row.id,
                        AgentRunRow.customer_id == owner.customer_id,
                        AgentRunRow.actor_subject == owner.subject,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if run is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                now = await self._database_now(database_session)
                if run.status != RunStatus.RUNNING.value:
                    return await self._authorized_run_view(database_session, owner, run)
                if run.durable_message is not None and (
                    run.claim_token is None or run.claim_token != command.claim_token
                ):
                    return await self._authorized_run_view(database_session, owner, run)
                run.usage = (
                    command.usage.model_dump(mode="json")
                    if command.usage is not None
                    else run.usage
                )
                self._settle_usage(run)
                run.model_step_count = max(run.model_step_count, command.model_step_count)
                run.tool_call_count = max(run.tool_call_count, command.tool_call_count)
                if run.session_version != session_row.version:
                    self._mark_interrupted(run, now)
                    return await self._authorized_run_view(database_session, owner, run)
                if self._expired(run, now) or run.cancel_requested:
                    self._mark_interrupted(run, now)
                    session_row.updated_at = now
                    session_row.last_activity_at = now
                    return await self._authorized_run_view(database_session, owner, run)

                denied_workflow = command.workflow is not None and not await self._workflow_allowed(
                    database_session, owner, command.workflow,
                    merchant=run.task_mode == "merchant_ops",
                )
                if denied_workflow or (
                    command.status is RunStatus.SUCCEEDED
                    and run.task_mode == "merchant_ops"
                    and not await self._merchant_allowed(database_session, owner)
                ):
                    command = replace(
                        command,
                        status=RunStatus.FAILED,
                        failure_category=FailureCategory.TASK_ACCESS_DENIED,
                        retryable=False,
                        user_text=None,
                        assistant_text=None,
                        presentation=None,
                        workflow=None,
                    )
                    run.workflow_plan = None
                if command.workflow is not None:
                    page = UiContext.model_validate(run.ui_context) if run.ui_context else None
                    inherited = (
                        WorkflowPlan.model_validate(run.workflow_plan)
                        if run.workflow_plan is not None else None
                    )
                    expected_id = (
                        page.workflow_id if page and page.workflow_id
                        else inherited.id if inherited is not None else run.id
                    )
                    if command.workflow.id != expected_id:
                        raise ValueError("Workflow identity does not match the admitted request")
                    run.workflow_plan = command.workflow.model_dump(mode="json")
                run.stage = command.status.value
                run.tool_name = None
                run.progress_sequence += 1
                run.status = command.status.value
                run.completed_at = now
                run.failure_category = (
                    command.failure_category.value if command.failure_category is not None else None
                )
                run.retryable = command.retryable
                run.updated_at = now
                session_row.updated_at = now
                session_row.last_activity_at = now
                if command.status is RunStatus.SUCCEEDED:
                    session_row.references = (await self._finished_references(
                        database_session, owner, run.session_id,
                        SessionReferences.model_validate(session_row.references),
                        command.presentation,
                    )).model_dump(mode="json")
                    user_text = clean_conversation_text(command.user_text or "", role="user")
                    assistant_text = clean_conversation_text(
                        command.assistant_text or "", role="assistant"
                    )
                    if session_row.title is None:
                        title = " ".join(user_text.split())
                        session_row.title = title[:40] + ("…" if len(title) > 40 else "")
                    database_session.add_all(
                        (
                            ConversationTurnRow(
                                tenant_id=owner.tenant_id,
                                id=uuid4(),
                                session_id=run.session_id,
                                run_id=run.id,
                                role="user",
                                content=user_text,
                                sequence_no=run.session_version * 2 - 1,
                                created_at=now,
                            ),
                            ConversationTurnRow(
                                tenant_id=owner.tenant_id,
                                id=uuid4(),
                                session_id=run.session_id,
                                run_id=run.id,
                                role="assistant",
                                content=assistant_text,
                                presentation=(
                                    command.presentation.model_dump(mode="json")
                                    if command.presentation is not None
                                    else None
                                ),
                                sequence_no=run.session_version * 2,
                                created_at=now,
                            ),
                        )
                    )
                return await self._authorized_run_view(database_session, owner, run)
        except SessionStoreError:
            raise
        except (IntegrityError, SQLAlchemyError, OSError, ValueError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def get_session(self, owner: SessionOwner, session_id: UUID) -> SessionView:
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                session_row = await database_session.scalar(
                    select(AgentSessionRow).where(
                        AgentSessionRow.tenant_id == owner.tenant_id,
                        AgentSessionRow.id == session_id,
                        AgentSessionRow.customer_id == owner.customer_id,
                        AgentSessionRow.actor_subject == owner.subject,
                    )
                )
                if session_row is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                pairs, history_truncated = await self._completed_history(
                    database_session, owner, session_id
                )
                return SessionView(
                    session_id=session_row.id,
                    status=SessionStatus(session_row.status),
                    created_at=session_row.created_at,
                    updated_at=session_row.updated_at,
                    last_activity_at=session_row.last_activity_at,
                    version=session_row.version,
                    history=pairs,
                    history_truncated=history_truncated,
                    title=session_row.title,
                )
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def delete_session(self, owner: SessionOwner, session_id: UUID) -> None:
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                session_row = await database_session.scalar(
                    select(AgentSessionRow)
                    .where(
                        AgentSessionRow.tenant_id == owner.tenant_id,
                        AgentSessionRow.id == session_id,
                        AgentSessionRow.customer_id == owner.customer_id,
                        AgentSessionRow.actor_subject == owner.subject,
                    )
                    .with_for_update()
                )
                if session_row is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                active_run = await database_session.scalar(
                    select(AgentRunRow.id)
                    .where(
                        AgentRunRow.tenant_id == owner.tenant_id,
                        AgentRunRow.session_id == session_id,
                        AgentRunRow.status == RunStatus.RUNNING.value,
                    )
                    .limit(1)
                )
                if active_run is not None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_BUSY)
                completed_runs = await database_session.scalars(
                    select(AgentRunRow).where(
                        AgentRunRow.tenant_id == owner.tenant_id,
                        AgentRunRow.session_id == session_id,
                    )
                )
                database_session.add_all(
                    AgentRunUsageArchiveRow(
                        tenant_id=row.tenant_id,
                        run_id=row.id,
                        customer_id=row.customer_id,
                        actor_subject=row.actor_subject,
                        started_at=row.started_at,
                        charged_tokens=row.charged_tokens,
                    )
                    for row in completed_runs
                )
                await database_session.flush()
                await database_session.delete(session_row)
            return
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def list_sessions(
        self,
        owner: SessionOwner,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> SessionPage:
        validate_page_limit(limit)
        position = decode_session_cursor(cursor)
        query = select(AgentSessionRow).where(
            AgentSessionRow.tenant_id == owner.tenant_id,
            AgentSessionRow.customer_id == owner.customer_id,
            AgentSessionRow.actor_subject == owner.subject,
        )
        if position is not None:
            query = query.where(
                tuple_(AgentSessionRow.last_activity_at, AgentSessionRow.id)
                < tuple_(literal(position[0]), literal(position[1]))
            )
        query = query.order_by(AgentSessionRow.last_activity_at.desc(), AgentSessionRow.id.desc())
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                rows = tuple(await database_session.scalars(query.limit(limit + 1)))
                summaries = tuple(
                    SessionSummary(
                        session_id=row.id,
                        status=SessionStatus(row.status),
                        created_at=row.created_at,
                        updated_at=row.updated_at,
                        last_activity_at=row.last_activity_at,
                        version=row.version,
                        title=row.title,
                    )
                    for row in rows[:limit]
                )
                has_more = len(rows) > limit
                return SessionPage(
                    summaries,
                    has_more,
                    encode_session_cursor(summaries[-1].last_activity_at, summaries[-1].session_id)
                    if has_more
                    else None,
                )
        except (SQLAlchemyError, OSError, ValueError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def list_turns(
        self,
        owner: SessionOwner,
        session_id: UUID,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> TurnPage:
        validate_page_limit(limit)
        position = decode_turn_cursor(cursor, session_id)
        user = aliased(ConversationTurnRow)
        assistant = aliased(ConversationTurnRow)
        query = (
            select(
                AgentRunRow.id,
                AgentRunRow.completed_at,
                AgentRunRow.session_version,
                user.content,
                assistant.content,
                assistant.presentation,
                AgentRunRow.task_mode,
                AgentRunRow.workflow_plan,
            )
            .join(
                user,
                and_(
                    user.tenant_id == AgentRunRow.tenant_id,
                    user.session_id == AgentRunRow.session_id,
                    user.run_id == AgentRunRow.id,
                    user.role == "user",
                    user.sequence_no == AgentRunRow.session_version * 2 - 1,
                ),
            )
            .join(
                assistant,
                and_(
                    assistant.tenant_id == AgentRunRow.tenant_id,
                    assistant.session_id == AgentRunRow.session_id,
                    assistant.run_id == AgentRunRow.id,
                    assistant.role == "assistant",
                    assistant.sequence_no == AgentRunRow.session_version * 2,
                ),
            )
            .where(
                AgentRunRow.tenant_id == owner.tenant_id,
                AgentRunRow.customer_id == owner.customer_id,
                AgentRunRow.actor_subject == owner.subject,
                AgentRunRow.session_id == session_id,
                AgentRunRow.status == RunStatus.SUCCEEDED.value,
                AgentRunRow.completed_at.is_not(None),
                AgentRunRow.session_version > (position or 0),
            )
            .order_by(AgentRunRow.session_version.asc())
            .limit(limit + 1)
        )
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                exists_session = await database_session.scalar(
                    select(AgentSessionRow.id).where(
                        AgentSessionRow.tenant_id == owner.tenant_id,
                        AgentSessionRow.customer_id == owner.customer_id,
                        AgentSessionRow.actor_subject == owner.subject,
                        AgentSessionRow.id == session_id,
                    )
                )
                if exists_session is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                rows = (await database_session.execute(query)).all()
                merchant_allowed = await self._merchant_allowed(database_session, owner)
                turns: list[CompletedTurn] = []
                byte_count = 0
                last_sequence = 0
                for (
                    run_id,
                    completed_at,
                    sequence,
                    user_text,
                    assistant_text,
                    snapshot,
                    mode,
                    workflow_snapshot,
                ) in rows:
                    workflow_allowed = (
                        workflow_snapshot is None or await self._workflow_allowed(
                            database_session, owner, WorkflowPlan.model_validate(workflow_snapshot),
                        )
                    )
                    if (mode == "merchant_ops" and not merchant_allowed) or not workflow_allowed:
                        assistant_text, snapshot = _REVOKED_TASK_ANSWER, None
                    pair = (
                        clean_conversation_text(user_text, role="user"),
                        clean_conversation_text(assistant_text, role="assistant"),
                    )
                    presentation = (
                        Presentation.model_validate(snapshot) if snapshot is not None else None
                    )
                    pair_bytes = sum(len(value.encode("utf-8")) for value in pair)
                    if presentation is not None:
                        pair_bytes += len(presentation.model_dump_json().encode("utf-8"))
                    if len(turns) == limit or byte_count + pair_bytes > MAX_PAGE_TEXT_BYTES:
                        break
                    turns.append(CompletedTurn(run_id, completed_at, pair, presentation))
                    byte_count += pair_bytes
                    last_sequence = sequence
                has_more = len(rows) > len(turns)
                return TurnPage(
                    tuple(turns),
                    has_more,
                    encode_turn_cursor(session_id, last_sequence) if has_more else None,
                )
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError, ValueError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def list_runs(
        self,
        owner: SessionOwner,
        session_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> RunPage:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("Invalid pagination")
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 1_000:
            raise ValueError("Invalid pagination")
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                session_row = await database_session.scalar(
                    select(AgentSessionRow.id).where(
                        AgentSessionRow.tenant_id == owner.tenant_id,
                        AgentSessionRow.id == session_id,
                        AgentSessionRow.customer_id == owner.customer_id,
                        AgentSessionRow.actor_subject == owner.subject,
                    )
                )
                if session_row is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                result = await database_session.scalars(
                    select(AgentRunRow)
                    .where(
                        AgentRunRow.tenant_id == owner.tenant_id,
                        AgentRunRow.session_id == session_id,
                        AgentRunRow.customer_id == owner.customer_id,
                        AgentRunRow.actor_subject == owner.subject,
                    )
                    .order_by(AgentRunRow.session_version.asc())
                    .offset(offset)
                    .limit(limit + 1)
                )
                rows = tuple(result)
                has_more = len(rows) > limit
                return RunPage(
                    runs=tuple([
                        await self._authorized_run_view(database_session, owner, row)
                        for row in rows[:limit]
                    ]),
                    has_more=has_more,
                    next_offset=offset + limit if has_more else None,
                )
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def interrupt_expired_runs(self, *, limit: int = _MAX_MAINTENANCE_LIMIT) -> int:
        self._validate_maintenance_limit(limit)
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                now = await self._database_now(database_session)
                rows = tuple(
                    await database_session.scalars(
                        select(AgentRunRow)
                        .where(
                            AgentRunRow.status == RunStatus.RUNNING.value,
                            AgentRunRow.execution_deadline_at <= now,
                        )
                        .order_by(AgentRunRow.execution_deadline_at.asc())
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                )
                for row in rows:
                    self._mark_interrupted(row, now)
                return len(rows)
        except (SQLAlchemyError, OSError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def prune_expired_sessions(
        self,
        *,
        retention_days: int = 30,
        limit: int = _MAX_MAINTENANCE_LIMIT,
    ) -> int:
        if (
            isinstance(retention_days, bool)
            or not isinstance(retention_days, int)
            or retention_days < 1
        ):
            raise ValueError("Invalid retention")
        self._validate_maintenance_limit(limit)
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                now = await self._database_now(database_session)
                active_run_exists = exists(
                    select(AgentRunRow.id).where(
                        AgentRunRow.tenant_id == AgentSessionRow.tenant_id,
                        AgentRunRow.session_id == AgentSessionRow.id,
                        AgentRunRow.status == RunStatus.RUNNING.value,
                    )
                )
                rows = tuple(
                    await database_session.scalars(
                        select(AgentSessionRow)
                        .where(
                            AgentSessionRow.last_activity_at < now - timedelta(days=retention_days),
                            ~active_run_exists,
                        )
                        .order_by(AgentSessionRow.last_activity_at.asc())
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                )
                for row in rows:
                    await database_session.delete(row)
                archived = await database_session.scalars(
                    select(AgentRunUsageArchiveRow)
                    .where(AgentRunUsageArchiveRow.started_at < now - timedelta(days=2))
                    .order_by(AgentRunUsageArchiveRow.started_at.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                for archived_row in archived:
                    await database_session.delete(archived_row)
                return len(rows)
        except (SQLAlchemyError, OSError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def _admit(
        self, database_session: AsyncSession, owner: SessionOwner, now: datetime
    ) -> None:
        # Tenant advisory lock serializes admission plus insertion across processes.
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        minute_start = now - timedelta(minutes=1)
        limits = self._limits
        for owner_scoped, concurrent, minute, daily in (
            (
                False,
                limits.tenant_concurrency,
                limits.tenant_requests_per_minute,
                limits.tenant_daily_tokens,
            ),
            (
                True,
                limits.owner_concurrency,
                limits.owner_requests_per_minute,
                limits.owner_daily_tokens,
            ),
        ):
            query = select(
                func.count().filter(
                    AgentRunRow.status == "running",
                    AgentRunRow.execution_deadline_at > now,
                ),
                func.count().filter(AgentRunRow.started_at > minute_start),
                func.coalesce(
                    func.sum(AgentRunRow.charged_tokens).filter(
                        AgentRunRow.started_at >= day_start
                    ),
                    0,
                ),
            ).where(
                AgentRunRow.tenant_id == owner.tenant_id,
                (AgentRunRow.started_at >= min(day_start, minute_start))
                | (AgentRunRow.status == "running"),
            )
            if owner_scoped:
                query = query.where(
                    AgentRunRow.customer_id == owner.customer_id,
                    AgentRunRow.actor_subject == owner.subject,
                )
            active, recent, used = (await database_session.execute(query)).one()
            archived_query = select(
                func.count().filter(AgentRunUsageArchiveRow.started_at > minute_start),
                func.coalesce(
                    func.sum(AgentRunUsageArchiveRow.charged_tokens).filter(
                        AgentRunUsageArchiveRow.started_at >= day_start
                    ),
                    0,
                ),
            ).where(
                AgentRunUsageArchiveRow.tenant_id == owner.tenant_id,
                AgentRunUsageArchiveRow.started_at >= min(day_start, minute_start),
            )
            if owner_scoped:
                archived_query = archived_query.where(
                    AgentRunUsageArchiveRow.customer_id == owner.customer_id,
                    AgentRunUsageArchiveRow.actor_subject == owner.subject,
                )
            archived_recent, archived_used = (await database_session.execute(archived_query)).one()
            if (
                active >= concurrent
                or recent + archived_recent >= minute
                or used + archived_used + limits.reservation_tokens > daily
            ):
                raise SessionStoreError(SessionStoreErrorCode.RESOURCE_LIMIT_REACHED)

    async def get_request(self, owner: SessionOwner, client_request_id: UUID) -> RunView:
        return await self._request_control(owner, client_request_id)

    async def claim_next(self) -> ClaimedRun | None:
        """Claim at most one admission. Claimed work is never eligible for another claim."""
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                run = await database_session.scalar(
                    select(AgentRunRow)
                    .where(
                        AgentRunRow.status == "running",
                        AgentRunRow.durable_message.is_not(None),
                        AgentRunRow.claim_token.is_(None),
                        AgentRunRow.cancel_requested.is_(False),
                    )
                    .order_by(AgentRunRow.created_at, AgentRunRow.id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                if run is None:
                    return None
                owner = SessionOwner(run.tenant_id, run.customer_id, run.actor_subject)
                now = await self._database_now(database_session)
                if self._expired(run, now):
                    self._mark_interrupted(run, now)
                    return None
                page = (
                    UiContext.model_validate(run.ui_context) if run.ui_context is not None else None
                )
                try:
                    inherited = self._run_view(run).workflow
                    workflow, workflow_goal = await self._continued_workflow(
                        database_session, owner, page,
                        workflow_id=inherited.id if inherited and inherited.id != run.id else None,
                    )
                except SessionStoreError as error:
                    if error.code not in (
                        SessionStoreErrorCode.SESSION_NOT_FOUND,
                        SessionStoreErrorCode.ACTOR_NOT_PROVISIONED,
                    ):
                        raise
                    run.status = RunStatus.FAILED.value
                    run.stage = "failed"
                    run.completed_at = now
                    run.updated_at = now
                    run.failure_category = FailureCategory.TASK_ACCESS_DENIED.value
                    run.retryable = False
                    run.progress_sequence += 1
                    run.workflow_plan = None
                    run.charged_tokens = 0
                    return None
                run.claim_token = uuid4()
                run.execution_deadline_at = now + self._execution_window
                run.updated_at = now
                run.progress_sequence += 1
                history, _ = await self._completed_history(database_session, owner, run.session_id)
                session_row = await database_session.scalar(
                    select(AgentSessionRow).where(
                        AgentSessionRow.tenant_id == owner.tenant_id,
                        AgentSessionRow.id == run.session_id,
                        AgentSessionRow.customer_id == owner.customer_id,
                        AgentSessionRow.actor_subject == owner.subject,
                    )
                )
                assert session_row is not None
                assert run.durable_message is not None
                references = await self._authorized_references(
                    database_session, owner, session_row.references,
                )
                previous_recommendation, recommendation_history = await self._recommendation_memory(
                    database_session, owner, run.session_id,
                    source_run_id=references.recommendation_source_run_id,
                )
                references = self._bind_recommendation_source(references, previous_recommendation)
                return ClaimedRun(
                    owner,
                    StartedRun(
                        self._run_view(run),
                        history,
                        references,
                        task_mode=run.task_mode,
                        ui_context=page,
                        workflow=workflow,
                        workflow_goal=workflow_goal,
                        reasoning_effort=run.reasoning_effort,
                        previous_recommendation=previous_recommendation,
                        recommendation_history=recommendation_history,
                    ),
                    run.durable_message,
                    run.claim_token,
                    run.execution_deadline_at,
                    response_mode=run.response_mode,
                    reasoning_effort=run.reasoning_effort,
                    task_mode=run.task_mode,
                    ui_context=page,
                )
        except (SQLAlchemyError, OSError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def get_request_input(self, owner: SessionOwner, client_request_id: UUID) -> DurableInput:
        result = await self._read_durable(owner, client_request_id)
        return result[0]

    async def get_request_result(self, owner: SessionOwner, client_request_id: UUID) -> ExistingRun:
        await self.get_request(owner, client_request_id)
        result = await self._read_durable(owner, client_request_id)
        if result[1].run.status is RunStatus.RUNNING:
            raise SessionStoreError(SessionStoreErrorCode.REQUEST_IN_PROGRESS)
        if result[1].run.status is RunStatus.SUCCEEDED and result[1].answer is None:
            raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
        return result[1]

    async def _read_durable(
        self, owner: SessionOwner, client_request_id: UUID
    ) -> tuple[DurableInput, ExistingRun]:
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                row = await database_session.scalar(
                    select(AgentRunRow).where(
                        AgentRunRow.tenant_id == owner.tenant_id,
                        AgentRunRow.customer_id == owner.customer_id,
                        AgentRunRow.actor_subject == owner.subject,
                        AgentRunRow.client_request_id == client_request_id,
                        AgentRunRow.durable_message.is_not(None),
                    )
                )
                if row is None or row.durable_message is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                command = BeginRunCommand(
                    owner,
                    row.id,
                    row.trace_id,
                    client_request_id,
                    row.session_id,
                    row.request_fingerprint,
                    row.durable_message,
                )
                return (
                    DurableInput(
                        row.durable_message,
                        row.session_id,
                        client_request_id,
                        response_mode=row.response_mode,
                        reasoning_effort=row.reasoning_effort,
                        task_mode=None if row.auto_task_mode else row.task_mode,
                        ui_context=(
                            UiContext.model_validate(row.ui_context)
                            if row.ui_context is not None else None
                        ),
                    ),
                    await self._existing_result(database_session, row, command),
                )
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError, ValueError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def update_claim_progress(
        self, owner: SessionOwner, client_request_id: UUID, progress: Progress, claim_token: UUID
    ) -> RunView:
        return await self._request_control(
            owner, client_request_id, progress=progress, claim_token=claim_token
        )

    async def cancel_request(self, owner: SessionOwner, client_request_id: UUID) -> RunView:
        return await self._request_control(owner, client_request_id, cancel=True)

    async def update_progress(
        self, owner: SessionOwner, client_request_id: UUID, progress: Progress
    ) -> RunView:
        return await self._request_control(owner, client_request_id, progress=progress)

    async def _request_control(
        self,
        owner: SessionOwner,
        client_request_id: UUID,
        *,
        cancel: bool = False,
        progress: Progress | None = None,
        claim_token: UUID | None = None,
    ) -> RunView:
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                row = await database_session.scalar(
                    select(AgentRunRow)
                    .where(
                        AgentRunRow.tenant_id == owner.tenant_id,
                        AgentRunRow.customer_id == owner.customer_id,
                        AgentRunRow.actor_subject == owner.subject,
                        AgentRunRow.client_request_id == client_request_id,
                    )
                    .with_for_update()
                )
                if row is None:
                    raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
                now = await self._database_now(database_session)
                if row.status == "running":
                    if self._expired(row, now):
                        self._mark_interrupted(row, now)
                    elif cancel and row.durable_message is not None and row.claim_token is None:
                        row.cancel_requested = True
                        self._mark_interrupted(row, now)
                        row.charged_tokens = 0
                    elif cancel and not row.cancel_requested:
                        row.cancel_requested = True
                        row.stage = "cancelling"
                        row.tool_name = None
                        row.progress_sequence += 1
                        row.updated_at = now
                    elif (
                        progress is not None
                        and not row.cancel_requested
                        and (
                            row.durable_message is None
                            or (claim_token is not None and row.claim_token == claim_token)
                        )
                    ):
                        row.stage = progress.stage
                        # Keep the existing progress-table CHECK constraint compatible.
                        # The exact batch tool identity remains in execution-step records.
                        row.tool_name = (
                            None if progress.tool_name == "propose_order_dispatch_batch"
                            else progress.tool_name
                        )
                        row.model_step_count = max(row.model_step_count, progress.model_step_count)
                        row.tool_call_count = max(row.tool_call_count, progress.tool_call_count)
                        row.usage = progress.usage.model_dump(mode="json")
                        row.progress_sequence += 1
                        row.updated_at = now
                return await self._authorized_run_view(database_session, owner, row)
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError, ValueError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def _resolve_begin_race(self, command: BeginRunCommand) -> ExistingRun:
        try:
            async with self._session_factory() as database_session, database_session.begin():
                await self._configure_transaction_limits(database_session)
                existing = await self._find_client_request(database_session, command)
                if existing is None:
                    raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
                return await self._existing_result(database_session, existing, command)
        except SessionStoreError:
            raise
        except (SQLAlchemyError, OSError):
            pass
        raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)

    async def _lock_or_create_session(
        self,
        database_session: AsyncSession,
        command: BeginRunCommand,
        now: datetime,
    ) -> AgentSessionRow:
        if command.session_id is not None:
            row = await database_session.scalar(
                select(AgentSessionRow)
                .where(
                    AgentSessionRow.tenant_id == command.owner.tenant_id,
                    AgentSessionRow.id == command.session_id,
                    AgentSessionRow.customer_id == command.owner.customer_id,
                    AgentSessionRow.actor_subject == command.owner.subject,
                )
                .with_for_update()
            )
            if row is None:
                raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
            return row
        row = AgentSessionRow(
            tenant_id=command.owner.tenant_id,
            id=uuid4(),
            customer_id=command.owner.customer_id,
            actor_subject=command.owner.subject,
            status=SessionStatus.ACTIVE.value,
            version=0,
            created_at=now,
            updated_at=now,
            last_activity_at=now,
        )
        database_session.add(row)
        await database_session.flush()
        return row

    async def _dispatch_source_session(
        self, database_session: AsyncSession, command: BeginRunCommand,
    ) -> UUID | None:
        page = command.ui_context
        if page is None or page.workflow_id is None:
            return None
        root = await database_session.scalar(select(AgentRunRow).where(
            AgentRunRow.tenant_id == command.owner.tenant_id,
            AgentRunRow.customer_id == command.owner.customer_id,
            AgentRunRow.actor_subject == command.owner.subject,
            AgentRunRow.id == page.workflow_id,
            AgentRunRow.workflow_plan.is_not(None),
        ))
        if root is None:
            raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        plan = WorkflowPlan.model_validate(root.workflow_plan)
        if plan.id != root.id:
            raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        if plan.task_mode != "merchant_ops" or not any(
            step.kind == "dispatch" for step in plan.steps
        ):
            return None
        if command.session_id is not None and command.session_id != root.session_id:
            raise SessionStoreError(SessionStoreErrorCode.REQUEST_CONFLICT)
        return root.session_id

    async def _find_client_request(
        self,
        database_session: AsyncSession,
        command: BeginRunCommand,
    ) -> AgentRunRow | None:
        return cast(
            AgentRunRow | None,
            await database_session.scalar(
                select(AgentRunRow).where(
                    AgentRunRow.tenant_id == command.owner.tenant_id,
                    AgentRunRow.customer_id == command.owner.customer_id,
                    AgentRunRow.actor_subject == command.owner.subject,
                    AgentRunRow.client_request_id == command.client_request_id,
                )
            ),
        )

    async def _existing_result(
        self,
        database_session: AsyncSession,
        run: AgentRunRow,
        command: BeginRunCommand,
    ) -> ExistingRun:
        if command.durable_message is not None and run.durable_message is None:
            raise SessionStoreError(SessionStoreErrorCode.REQUEST_CONFLICT)
        if run.request_fingerprint != command.request_fingerprint or (
            command.session_id is not None and run.session_id != command.session_id
        ):
            raise SessionStoreError(SessionStoreErrorCode.REQUEST_CONFLICT)
        if run.status == RunStatus.RUNNING.value and command.durable_message is None:
            raise SessionStoreError(SessionStoreErrorCode.REQUEST_IN_PROGRESS)
        answer: str | None = None
        presentation: Presentation | None = None
        view = await self._authorized_run_view(database_session, command.owner, run)
        if run.status == RunStatus.SUCCEEDED.value:
            assistant = await database_session.scalar(
                select(ConversationTurnRow).where(
                    ConversationTurnRow.tenant_id == run.tenant_id,
                    ConversationTurnRow.run_id == run.id,
                    ConversationTurnRow.role == "assistant",
                )
            )
            if assistant is not None:
                if (run.workflow_plan is not None and view.workflow is None) or (
                    run.task_mode == "merchant_ops" and not await self._merchant_allowed(
                        database_session, command.owner,
                    )
                ):
                    answer = _REVOKED_TASK_ANSWER
                else:
                    answer = assistant.content
                    if assistant.presentation is not None:
                        presentation = Presentation.model_validate(assistant.presentation)
        return ExistingRun(
            run=view,
            answer=answer,
            presentation=presentation,
        )

    async def _continued_workflow(
        self, database_session: AsyncSession, owner: SessionOwner, page: UiContext | None,
        *, workflow_id: UUID | None = None,
    ) -> tuple[WorkflowPlan | None, str | None]:
        root_id = page.workflow_id if page and page.workflow_id else workflow_id
        if root_id is None:
            return None, None
        original = await database_session.scalar(select(AgentRunRow).where(
            AgentRunRow.tenant_id == owner.tenant_id,
            AgentRunRow.id == root_id,
            AgentRunRow.customer_id == owner.customer_id,
            AgentRunRow.actor_subject == owner.subject,
            AgentRunRow.workflow_plan.is_not(None),
        ))
        if original is None:
            raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        workflow = self._run_view(original).workflow
        if workflow is None or workflow.id != original.id:
            raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        if not await self._workflow_allowed(
            database_session, owner, workflow, merchant=original.task_mode == "merchant_ops",
        ):
            raise SessionStoreError(SessionStoreErrorCode.ACTOR_NOT_PROVISIONED)
        goal = original.durable_message
        if goal is None:
            raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND)
        try:
            goal = clean_conversation_text(goal, role="user")
        except ValueError:
            raise SessionStoreError(SessionStoreErrorCode.SESSION_NOT_FOUND) from None
        family = tuple(await database_session.scalars(select(AgentRunRow).where(
            AgentRunRow.tenant_id == owner.tenant_id,
            AgentRunRow.customer_id == owner.customer_id,
            AgentRunRow.actor_subject == owner.subject,
            AgentRunRow.status != "running",
            AgentRunRow.workflow_plan.is_not(None),
            or_(AgentRunRow.id == root_id,
                AgentRunRow.ui_context["workflow_id"].astext == str(root_id),
                AgentRunRow.workflow_plan["id"].astext == str(root_id)),
        ).order_by(AgentRunRow.created_at.desc(), AgentRunRow.id.desc()).limit(1000)))
        for row in family:
            try:
                latest = WorkflowPlan.model_validate(row.workflow_plan)
            except ValueError:
                continue
            if latest.id == root_id:
                workflow = latest
                break
        if not await self._workflow_allowed(
            database_session, owner, workflow, merchant=original.task_mode == "merchant_ops",
        ):
            raise SessionStoreError(SessionStoreErrorCode.ACTOR_NOT_PROVISIONED)
        workflow = await restore_legacy_dispatch(
            database_session, ActorContext(owner.tenant_id, owner.customer_id, owner.subject),
            original, workflow, family,
        )
        return workflow, goal

    async def _authorized_run_view(
        self, database_session: AsyncSession, owner: SessionOwner, row: AgentRunRow,
    ) -> RunView:
        view = self._run_view(row)
        if view.workflow is not None and not await self._workflow_allowed(
            database_session, owner, view.workflow, merchant=row.task_mode == "merchant_ops",
        ):
            return replace(view, workflow=None)
        return view

    @staticmethod
    async def _workflow_allowed(
        database_session: AsyncSession, owner: SessionOwner, workflow: WorkflowPlan,
        *, merchant: bool = False,
    ) -> bool:
        if not merchant and merchant_access_allowed(workflow, None):
            return True
        role = await database_session.scalar(select(CatalogMembershipRow.role).where(
            CatalogMembershipRow.tenant_id == owner.tenant_id,
            CatalogMembershipRow.customer_id == owner.customer_id,
            CatalogMembershipRow.actor_subject == owner.subject,
            CatalogMembershipRow.is_active.is_(True),
        ))
        return (not merchant or role is not None) and merchant_access_allowed(workflow, role)

    @staticmethod
    async def _merchant_allowed(database_session: AsyncSession, owner: SessionOwner) -> bool:
        return (
            await database_session.scalar(
                select(CatalogMembershipRow.customer_id).where(
                    CatalogMembershipRow.tenant_id == owner.tenant_id,
                    CatalogMembershipRow.customer_id == owner.customer_id,
                    CatalogMembershipRow.actor_subject == owner.subject,
                    CatalogMembershipRow.is_active.is_(True),
                    CatalogMembershipRow.role.in_(("catalog_editor", "catalog_manager")),
                )
            )
            is not None
        )

    async def _authorized_references(
        self,
        database_session: AsyncSession,
        owner: SessionOwner,
        snapshot: object,
    ) -> SessionReferences:
        references = SessionReferences.model_validate(snapshot)
        if references.selected_task == "merchant_ops" and not await self._merchant_allowed(
            database_session,
            owner,
        ):
            return SessionReferences()
        return references

    async def _owner_is_provisioned(
        self,
        database_session: AsyncSession,
        owner: SessionOwner,
    ) -> bool:
        return (
            await database_session.scalar(
                select(CustomerRow.id).where(
                    CustomerRow.tenant_id == owner.tenant_id,
                    CustomerRow.id == owner.customer_id,
                )
            )
            is not None
        )

    async def _running_run(
        self,
        database_session: AsyncSession,
        owner: SessionOwner,
        session_id: UUID,
    ) -> AgentRunRow | None:
        return cast(
            AgentRunRow | None,
            await database_session.scalar(
                select(AgentRunRow)
                .where(
                    AgentRunRow.tenant_id == owner.tenant_id,
                    AgentRunRow.session_id == session_id,
                    AgentRunRow.status == RunStatus.RUNNING.value,
                )
                .with_for_update()
            ),
        )

    async def _finished_references(
        self, database_session: AsyncSession, owner: SessionOwner, session_id: UUID,
        previous: SessionReferences, presentation: Presentation | None,
    ) -> SessionReferences:
        """Project an explanation against owned latest memory inside the finish transaction.

        The current turn has not been inserted yet. Recovery therefore sees prior
        completed attempts and preserves its unavailable-attempt boundary. Only
        canonical latest is normalized here; displayed candidates/current policy
        must not be replaced with an older source's data or the latest list.
        """
        task = next((b.data for b in reversed(presentation.blocks)
                     if isinstance(b, TaskOutcomeBlock)), None) if presentation else None
        if (task is not None and task.task_mode == 'shopping'
                and task.intent == 'explain_recommendation'):
            latest, _ = await self._recommendation_memory(
                database_session, owner, session_id,
                source_run_id=previous.recommendation_source_run_id,
            )
            latest_task = next((b.data for b in reversed(latest.blocks)
                                if isinstance(b, TaskOutcomeBlock)), None) if latest else None
            previous = previous.model_copy(update={
                'recommendation_source_run_id': latest_task.recommendation_source_run_id
                if latest_task is not None else None,
            })
        return project_references(previous, presentation)

    @staticmethod
    def _bind_recommendation_source(
        references: SessionReferences, presentation: Presentation | None,
    ) -> SessionReferences:
        task = next((b.data for b in reversed(presentation.blocks)
                     if isinstance(b, TaskOutcomeBlock)), None) if presentation else None
        updates: dict[str, object] = {
            "recommendation_source_run_id": task.recommendation_source_run_id if task else None,
        }
        if (task is not None and references.recommendation_source_run_id is None
                and references.displayed_recommendation_source_run_id is None):
            # Old snapshots retained search cards beyond the actual named choices.
            # Correct only the returned continuation memory, never historical UI.
            candidates = tuple(r.product_id for r in task.recommendations)
            updates["candidate_product_ids"] = candidates
            updates["candidates_truncated"] = False
            preserved = tuple(identity for identity in (
                references.selected_product_id, references.focused_product_id,
            ) if identity is not None and identity not in candidates)
            updates["product_ids"] = tuple(dict.fromkeys((*preserved, *references.product_ids)))[:8]
        return references.model_copy(update=updates)

    async def _previous_recommendation(
        self, database_session: AsyncSession, owner: SessionOwner, session_id: UUID,
        *, source_run_id: UUID | None = None,
    ) -> Presentation | None:
        previous, _ = await self._recommendation_memory(
            database_session, owner, session_id, source_run_id=source_run_id,
        )
        return previous

    async def _recommendation_memory(
        self, database_session: AsyncSession, owner: SessionOwner, session_id: UUID,
        *, source_run_id: UUID | None = None,
    ) -> tuple[Presentation | None, tuple[Presentation, ...]]:
        # Historical facts explain earlier choices only. This query never grants
        # access to a product or authorizes fresh prices, stock or transactions.
        statement = select(
            AgentRunRow.id, ConversationTurnRow.presentation, ConversationTurnRow.content,
        ).join(
            ConversationTurnRow,
            (ConversationTurnRow.tenant_id == AgentRunRow.tenant_id)
            & (ConversationTurnRow.run_id == AgentRunRow.id),
        ).where(
            AgentRunRow.tenant_id == owner.tenant_id,
            AgentRunRow.session_id == session_id,
            AgentRunRow.customer_id == owner.customer_id,
            AgentRunRow.actor_subject == owner.subject,
            AgentRunRow.status == RunStatus.SUCCEEDED.value,
            or_(AgentRunRow.task_mode == "shopping", AgentRunRow.task_mode.is_(None)),
            ConversationTurnRow.session_id == session_id,
            ConversationTurnRow.role == "assistant",
            ConversationTurnRow.presentation.is_not(None),
        )

        async def source_snapshot(source: UUID) -> Presentation | None:
            row = (await database_session.execute(
                statement.where(AgentRunRow.id == source).limit(1),
            )).first()
            if row is None:
                return None
            try:
                snapshot = Presentation.model_validate(row.presentation)
                return recover_recommendation(snapshot, row.content, row.id)
            except ValueError:
                return None

        # A pointer to an older set cannot jump over a newer unavailable attempt.
        # Inspect the bounded actual attempt history before following that pointer.
        fallback_source = source_run_id
        rows = tuple(await database_session.execute(statement.order_by(
            AgentRunRow.session_version.desc(), AgentRunRow.id.desc(),
        ).limit(20)))
        from ecommerce_agent.agent.runtime.recommendation_history import complete_recommendation

        history: list[Presentation] = []
        sources: set[UUID] = set()
        for row in rows:
            try:
                snapshot = Presentation.model_validate(row.presentation)
                recovered = recover_recommendation(snapshot, row.content, row.id)
            except ValueError:
                continue
            if recovered is None or not complete_recommendation(recovered):
                continue
            recovered_task = next(b.data for b in reversed(recovered.blocks)
                                  if isinstance(b, TaskOutcomeBlock))
            source = recovered_task.recommendation_source_run_id
            if source is not None and source not in sources:
                history.append(recovered)
                sources.add(source)
            if len(history) == 8:
                break
        for row in rows:
            try:
                snapshot = Presentation.model_validate(row.presentation)
            except ValueError:
                continue
            task = next((b.data for b in reversed(snapshot.blocks)
                         if isinstance(b, TaskOutcomeBlock)), None)
            if task is None or task.task_mode != "shopping":
                continue
            if task.intent in {'recommend', 'revise_recommendation'}:
                if task.answer_scope == 'constraints':
                    continue
                recovered = recover_recommendation(snapshot, row.content, row.id)
                # Missing or failed modern choices do not identify a newer list.
                # Older saved answers remain intact and may still be viewed.
                return (recovered if task.outcome == 'verified' else None), tuple(history)
            if (fallback_source is None
                    and task.recommendation_source_run_id not in (None, row.id)):
                fallback_source = task.recommendation_source_run_id
        if fallback_source is not None:
            original = await source_snapshot(fallback_source)
            if original is not None:
                task = next((b.data for b in reversed(original.blocks)
                             if isinstance(b, TaskOutcomeBlock)), None)
                if task is not None and task.outcome == 'verified':
                    return original, tuple(history)
        return None, tuple(history)

    async def _completed_history(
        self,
        database_session: AsyncSession,
        owner: SessionOwner,
        session_id: UUID,
    ) -> tuple[tuple[tuple[str, str], ...], bool]:
        rows = tuple(
            await database_session.execute(
                select(
                    ConversationTurnRow.sequence_no,
                    ConversationTurnRow.role,
                    ConversationTurnRow.content,
                    AgentRunRow.task_mode,
                    AgentRunRow.workflow_plan,
                )
                .join(
                    AgentRunRow,
                    (ConversationTurnRow.tenant_id == AgentRunRow.tenant_id)
                    & (ConversationTurnRow.run_id == AgentRunRow.id),
                )
                .where(
                    ConversationTurnRow.tenant_id == owner.tenant_id,
                    ConversationTurnRow.session_id == session_id,
                    AgentRunRow.customer_id == owner.customer_id,
                    AgentRunRow.actor_subject == owner.subject,
                    AgentRunRow.status == RunStatus.SUCCEEDED.value,
                )
                .order_by(ConversationTurnRow.sequence_no.desc())
                .limit(22)
            )
        )
        rows = tuple(reversed(rows))
        merchant_allowed = await self._merchant_allowed(database_session, owner)
        pairs: list[tuple[str, str]] = []
        for index in range(0, len(rows) - 1, 2):
            _, user_role, user_text, _, _ = rows[index]
            _, assistant_role, assistant_text, task_mode, workflow_snapshot = rows[index + 1]
            workflow_allowed = (
                workflow_snapshot is None or await self._workflow_allowed(
                    database_session, owner, WorkflowPlan.model_validate(workflow_snapshot),
                )
            )
            if (task_mode == "merchant_ops" and not merchant_allowed) or not workflow_allowed:
                assistant_text = _REVOKED_TASK_ANSWER
            if user_role == "user" and assistant_role == "assistant":
                pairs.append((user_text, assistant_text))
        retained, pair_truncated = recent_completed_pairs(tuple(pairs))
        has_older_turn = await database_session.scalar(
            select(ConversationTurnRow.id)
            .join(
                AgentRunRow,
                (ConversationTurnRow.tenant_id == AgentRunRow.tenant_id)
                & (ConversationTurnRow.run_id == AgentRunRow.id),
            )
            .where(
                ConversationTurnRow.tenant_id == owner.tenant_id,
                ConversationTurnRow.session_id == session_id,
                AgentRunRow.customer_id == owner.customer_id,
                AgentRunRow.actor_subject == owner.subject,
                AgentRunRow.status == RunStatus.SUCCEEDED.value,
                ConversationTurnRow.sequence_no < (rows[0].sequence_no if rows else 1),
            )
            .limit(1)
        )
        return retained, pair_truncated or has_older_turn is not None

    @staticmethod
    async def _database_now(database_session: AsyncSession) -> datetime:
        now = await database_session.scalar(select(func.clock_timestamp()))
        if not isinstance(now, datetime):
            raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
        if now.tzinfo is None:
            return now.replace(tzinfo=UTC)
        return now

    async def _configure_transaction_limits(self, database_session: AsyncSession) -> None:
        milliseconds = self._transaction_timeout_milliseconds
        await database_session.execute(text(f"SET LOCAL lock_timeout = '{milliseconds}ms'"))
        await database_session.execute(text(f"SET LOCAL statement_timeout = '{milliseconds}ms'"))

    @staticmethod
    def _expired(run: AgentRunRow, now: datetime) -> bool:
        return run.execution_deadline_at <= now

    @staticmethod
    def _settle_usage(run: AgentRunRow) -> None:
        if run.durable_message is not None and run.claim_token is None:
            run.charged_tokens = 0
            return
        usage = RunUsage.model_validate(run.usage) if run.usage is not None else None
        known_tokens = (usage.input_tokens or 0) + (usage.output_tokens or 0) if usage else 0
        # Interrupted cleanup can lack command usage even after a tool-stage
        # checkpoint established complete consumption. Use effective persisted
        # evidence; a pending model call records incomplete usage before dispatch.
        run.charged_tokens = (
            known_tokens
            if usage is not None and usage.complete
            else max(run.reserved_tokens, known_tokens)
        )

    @staticmethod
    def _mark_interrupted(run: AgentRunRow, now: datetime) -> None:
        PostgresSessionStore._settle_usage(run)
        run.stage = "interrupted"
        run.tool_name = None
        run.progress_sequence += 1
        run.status = RunStatus.INTERRUPTED.value
        run.completed_at = now
        run.failure_category = FailureCategory.INTERRUPTED.value
        run.retryable = False
        run.updated_at = now

    @staticmethod
    def _run_view(row: AgentRunRow) -> RunView:
        return RunView(
            run_id=row.id,
            session_id=row.session_id,
            trace_id=row.trace_id,
            client_request_id=row.client_request_id,
            status=RunStatus(row.status),
            started_at=row.started_at,
            completed_at=row.completed_at,
            failure_category=(
                FailureCategory(row.failure_category) if row.failure_category is not None else None
            ),
            model_step_count=row.model_step_count,
            tool_call_count=row.tool_call_count,
            retryable=row.retryable,
            created_at=row.created_at,
            updated_at=row.updated_at,
            stage=cast(Stage, row.stage),
            progress_sequence=row.progress_sequence,
            tool_name=cast(SafeToolName | None, row.tool_name),
            cancel_requested=row.cancel_requested,
            usage=RunUsage.model_validate(row.usage) if row.usage is not None else None,
            workflow=(
                WorkflowPlan.model_validate(row.workflow_plan)
                if row.workflow_plan is not None else None
            ),
        )

    @staticmethod
    def _validate_maintenance_limit(limit: int) -> None:
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= _MAX_MAINTENANCE_LIMIT
        ):
            raise ValueError("Invalid maintenance limit")
