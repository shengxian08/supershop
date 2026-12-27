import hashlib
import json
from dataclasses import replace
from typing import cast
from uuid import UUID, uuid4

import pytest

from ecommerce_agent.agent.application.contracts import AgentChatSuccess
from ecommerce_agent.agent.application.persistent import (
    PersistentAgentChatService,
    _request_fingerprint,
)
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.contracts import ConversationMessage
from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.contracts import AgentRunResult, AgentRunSuccess
from ecommerce_agent.sessions.models import BeginRunCommand, SessionOwner
from ecommerce_agent.tools.contracts import ToolContext
from tests.agent.application.test_persistent_service import RecordingRunner, RecordingStore, context

EFFORTS: tuple[ReasoningEffort, ...] = ("low", "medium", "high", "xhigh")


class EffortRunner:
    def __init__(self) -> None:
        self.efforts: list[ReasoningEffort | None] = []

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
        reasoning_effort: ReasoningEffort | None = None,
    ) -> AgentRunResult:
        self.efforts.append(reasoning_effort)
        return AgentRunSuccess(run_id=run_id, answer="ok", model_steps=1, tool_calls=0)


def test_effort_fingerprint_keeps_legacy_none_and_distinguishes_all_four_gears() -> None:
    message, session_id = "check order", uuid4()
    legacy = hashlib.sha256(json.dumps(
        {"message": message, "session_id": str(session_id)},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()
    assert _request_fingerprint(message, session_id, None) == legacy
    assert _request_fingerprint(message, session_id, None, reasoning_effort=None) == legacy
    fingerprints = {
        _request_fingerprint(message, session_id, None, reasoning_effort=effort)
        for effort in EFFORTS
    }
    assert len(fingerprints) == 4
    assert legacy not in fingerprints


@pytest.mark.parametrize("effort", EFFORTS)
@pytest.mark.asyncio
async def test_stateless_service_forwards_explicit_effort(effort: ReasoningEffort) -> None:
    runner = EffortRunner()
    result = await AgentChatService(runner).chat(
        context=context(), message="check order", reasoning_effort=effort,
    )
    assert isinstance(result, AgentChatSuccess)
    assert result.answer == "ok"
    assert runner.efforts == [effort]


@pytest.mark.parametrize("effort", EFFORTS)
@pytest.mark.asyncio
async def test_synchronous_service_reserves_and_forwards_effort(effort: ReasoningEffort) -> None:
    store, runner = RecordingStore(), EffortRunner()
    result = await PersistentAgentChatService(runner, store).chat(
        context=context(), message="check order", reasoning_effort=effort,
    )
    assert result.answer == "ok"
    assert store.begins[0].reasoning_effort == effort
    assert runner.efforts == [effort]


@pytest.mark.asyncio
async def test_absent_effort_keeps_old_runner_keyword_contract() -> None:
    store = RecordingStore()
    runner = RecordingRunner(store)
    result = await PersistentAgentChatService(runner, store).chat(
        context=context(), message="check order",
    )
    assert result.answer == "最终回答"
    assert len(runner.calls) == 1
    assert store.begins[0].reasoning_effort is None


@pytest.mark.parametrize("invalid", ["none", "max", "HIGH", 1, True])
def test_begin_command_rejects_invalid_reasoning_effort(invalid: object) -> None:
    request = context()
    owner = SessionOwner(request.actor.tenant_id, request.actor.customer_id, "test-subject")
    command = BeginRunCommand(owner, uuid4(), uuid4(), uuid4(), None, "a" * 64)
    with pytest.raises(ValueError, match="Invalid session command"):
        replace(command, reasoning_effort=cast(ReasoningEffort, invalid))
