from dataclasses import replace
from typing import Any

import pytest

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.sessions.models import BeginRunCommand, ExistingRun, StartedRun
from tests.agent.application.test_persistent_service import RecordingStore, context
from tests.unit.sessions.test_recommendation_memory import snapshot


@pytest.mark.asyncio
async def test_persistent_runner_receives_saved_snapshot_only_when_present() -> None:
    saved = snapshot()

    class MemoryStore(RecordingStore):
        async def begin_run(self, command: BeginRunCommand) -> StartedRun | ExistingRun:
            started = await super().begin_run(command)
            assert isinstance(started, StartedRun)
            return replace(started, previous_recommendation=saved)

    class Runner:
        received: Presentation | None = None

        async def run(self, **kwargs: Any) -> AgentRunSuccess:
            self.received = kwargs.get("previous_recommendation")
            return AgentRunSuccess(
                run_id=kwargs["run_id"], answer="历史理由", model_steps=1, tool_calls=0
            )

    runner = Runner()
    result = await PersistentAgentChatService(runner, MemoryStore()).chat(
        context=context(), message="为什么"
    )
    assert result.answer == "历史理由"
    assert runner.received == saved
