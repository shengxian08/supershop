# ruff: noqa: RUF001 -- synthetic Chinese user goals retain natural punctuation.
import hashlib
import json
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.application.persistent import (
    PersistentAgentChatService,
    _request_fingerprint,
)
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.contracts import ConversationMessage
from ecommerce_agent.agent.models.interaction import UiContext, UiEntity, WorkflowPlan, WorkflowStep
from ecommerce_agent.agent.models.preferences import ResponseMode
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import AgentRunResult, AgentRunSuccess
from ecommerce_agent.commerce.agent_workflows import WorkflowError
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    FailureCategory,
    FinishRunCommand,
    RunStatus,
    RunView,
    SessionOwner,
    StartedRun,
)
from ecommerce_agent.tools.contracts import ToolContext
from tests.agent.application.test_persistent_service import RecordingStore, context


def workflow_plan(run_id: UUID) -> WorkflowPlan:
    return WorkflowPlan(
        id=run_id,
        title="比较已选商品",
        status="needs_input",
        steps=(WorkflowStep(id="compare", kind="compare", title="比较商品", status="needs_input"),),
    )


def legacy_context_near_budget() -> dict[str, object]:
    entities = [
        {"kind": "product", "id": str(UUID(int=index + 1)), "label": "x" * 200}
        for index in range(28)
    ]
    value: dict[str, object] = {
        "version": 1, "page": "shop", "selection": entities[:8], "candidates": entities[8:],
        "truncated": False, "filters": {}, "workflow_id": None,
    }
    extra = 8180 - len(json.dumps(value, ensure_ascii=False).encode())
    entities[0]["label"] = (
        "中" * (extra // 2) + ("é" if extra % 2 else "") + "x" * (200 - extra // 2 - extra % 2)
    )
    assert len(json.dumps(value, ensure_ascii=False).encode()) == 8180
    return value


class ContextRunner:
    def __init__(self) -> None:
        self.contexts: list[UiContext | None] = []
        self.workflows: list[WorkflowPlan | None] = []
        self.goals: list[str | None] = []

    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
        history: tuple[ConversationMessage, ...] = (),
        references: SessionReferences = EMPTY_REFERENCES,
        response_mode: ResponseMode | None = None,
        task_mode: TaskMode | None = None,
        ui_context: UiContext | None = None,
        workflow: WorkflowPlan | None = None,
        workflow_goal: str | None = None,
    ) -> AgentRunResult:
        self.contexts.append(ui_context)
        self.workflows.append(workflow)
        self.goals.append(workflow_goal)
        result = AgentRunSuccess(run_id=run_id, answer="请补充条件", model_steps=1, tool_calls=0)
        return result.model_copy(update={"workflow": workflow or workflow_plan(run_id)})


class ContextStore(RecordingStore):
    async def finish_run(self, owner: SessionOwner, command: FinishRunCommand) -> RunView:
        return replace(await super().finish_run(owner, command), workflow=command.workflow)


def test_context_fingerprint_preserves_legacy_digest_and_changes_with_selection() -> None:
    fields = {"message": "比较一下", "session_id": None}
    legacy = hashlib.sha256(
        json.dumps(
            fields,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    assert _request_fingerprint("比较一下", None, None) == legacy
    selected = UiContext(page="shop", selection=(UiEntity(kind="product", id=uuid4()),))
    other = UiContext(page="shop", selection=(UiEntity(kind="product", id=uuid4()),))
    fingerprint = _request_fingerprint("比较一下", None, None, ui_context=selected)
    assert fingerprint != legacy
    assert fingerprint != _request_fingerprint("比较一下", None, None, ui_context=other)
    assert fingerprint == _request_fingerprint(
        "比较一下",
        None,
        None,
        ui_context=UiContext.model_validate(selected.model_dump()),
    )


def test_default_candidate_prefix_preserves_existing_context_fingerprint() -> None:
    page = UiContext(
        page="shop", truncated=True,
        candidates_prefix=False,
        candidates=(UiEntity(kind="product", id=UUID(int=17)),),
    )
    old_context = page.model_dump(mode="json", exclude={"candidates_prefix"})
    old_fields = {
        "message": "看看第二件", "session_id": None, "ui_context": old_context,
    }
    expected = hashlib.sha256(json.dumps(
        old_fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()
    assert _request_fingerprint("看看第二件", None, None, ui_context=page) == expected
    assert _request_fingerprint(
        "看看第二件", None, None,
        ui_context=page.model_copy(update={"candidates_prefix": True}),
    ) != expected


def test_legacy_near_budget_context_keeps_false_default_without_spending_more_bytes() -> None:
    original = legacy_context_near_budget()
    restored = UiContext.model_validate(original)
    assert not restored.candidates_prefix
    assert restored.model_dump(mode="json") == original
    assert len(json.dumps(restored.model_dump(mode="json"), ensure_ascii=False).encode()) == 8180
    with pytest.raises(ValidationError):
        UiContext.model_validate({**original, "candidates_prefix": True})


@pytest.mark.asyncio
async def test_stateless_service_passes_page_hints_and_maps_workflow() -> None:
    runner = ContextRunner()
    request = context()
    page = UiContext(page="shop", selection=(UiEntity(kind="product", id=uuid4()),))
    result = await AgentChatService(runner).chat(
        context=request,
        message="比较一下",
        ui_context=page,
    )
    assert runner.contexts == [page]
    assert result.workflow == workflow_plan(request.run_id)


@pytest.mark.asyncio
async def test_sync_chat_persists_context_and_evidence_workflow() -> None:
    store = ContextStore()
    runner = ContextRunner()
    request = context()
    page = UiContext(page="shop", filters={"max_price": "300"})
    result = await PersistentAgentChatService(runner, store).chat(
        context=request,
        message="比较一下",
        ui_context=page,
    )
    assert runner.contexts == [page]
    assert store.begins[0].ui_context == page
    assert store.finishes[0].workflow == workflow_plan(request.run_id)
    assert result.run.workflow == workflow_plan(request.run_id)


@pytest.mark.asyncio
async def test_continuation_runner_uses_server_workflow_and_current_projection() -> None:
    root = workflow_plan(uuid4())
    refreshed = root.model_copy(update={"summary": "已重新检查当前状态"})

    class ContinuationStore(ContextStore):
        async def begin_run(self, command: BeginRunCommand) -> StartedRun:
            started = await super().begin_run(command)
            assert isinstance(started, StartedRun)
            return replace(started, workflow=root, workflow_goal="原查询预算300元，数量2，不付款")

    class Reader:
        async def get(self, actor: object, workflow_id: UUID) -> WorkflowPlan:
            assert workflow_id == root.id
            return refreshed

    store = ContinuationStore()
    runner = ContextRunner()
    page = UiContext(page="agent", workflow_id=root.id)
    await PersistentAgentChatService(runner, store, workflow_reader=Reader()).chat(
        context=context(),
        message="继续",
        ui_context=page,
    )
    assert runner.workflows == [refreshed]
    assert store.finishes[0].workflow is refreshed


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["WORKFLOW_NOT_FOUND", "WORKFLOW_ACCESS_DENIED"])
async def test_continuation_permission_is_checked_before_the_runner(code: str) -> None:
    root = workflow_plan(uuid4())

    class ContinuationStore(ContextStore):
        async def begin_run(self, command: BeginRunCommand) -> StartedRun:
            started = await super().begin_run(command)
            assert isinstance(started, StartedRun)
            return replace(started, workflow=root, workflow_goal="原查询预算300元，数量2，不付款")

    class Reader:
        async def get(self, actor: object, workflow_id: UUID) -> WorkflowPlan:
            raise WorkflowError(code)  # type: ignore[arg-type]

    runner = ContextRunner()
    store = ContinuationStore()
    result = await PersistentAgentChatService(runner, store, workflow_reader=Reader()).chat(
        context=context(),
        message="继续",
        ui_context=UiContext(page="agent", workflow_id=root.id),
    )
    assert runner.contexts == []
    assert result.run.status is RunStatus.FAILED
    assert result.run.failure_category is FailureCategory.TASK_ACCESS_DENIED
    assert result.run.workflow is None


@pytest.mark.asyncio
async def test_automatic_workflow_passes_owned_goal_without_injecting_ui_context() -> None:
    root = workflow_plan(uuid4())
    goal = "比较300元以内耳机，数量2，不付款"

    class ContinuationStore(ContextStore):
        async def begin_run(self, command: BeginRunCommand) -> StartedRun:
            started = await super().begin_run(command)
            assert isinstance(started, StartedRun)
            return replace(started, workflow=root, workflow_goal=goal)

    class Reader:
        async def get(self, actor: object, workflow_id: UUID) -> WorkflowPlan:
            assert workflow_id == root.id
            return root

    store, runner = ContinuationStore(), ContextRunner()
    page = UiContext(page="agent")
    result = await PersistentAgentChatService(runner, store, workflow_reader=Reader()).chat(
        context=context(),
        message="2件",
        ui_context=page,
    )
    assert runner.workflows == [root] and runner.goals == [goal]
    assert runner.contexts == [page] and store.begins[0].ui_context == page
    assert result.run.workflow is not None and result.run.workflow.id == root.id
