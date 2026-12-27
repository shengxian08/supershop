"""Optional historical source transport uses the real persistent coordinator."""
from dataclasses import replace
from typing import Any

import pytest

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.sessions.models import BeginRunCommand, ExistingRun, StartedRun
from tests.agent.application.test_persistent_service import RecordingStore, context
from tests.agent.runtime.test_historical_explanation_v58 import SNAPSHOTS


@pytest.mark.asyncio
@pytest.mark.parametrize('with_history', [False, True])
async def test_started_source_tuple_is_forwarded_only_when_nonempty(with_history: bool) -> None:
    class MemoryStore(RecordingStore):
        async def begin_run(self, command: BeginRunCommand) -> StartedRun | ExistingRun:
            started = await super().begin_run(command)
            assert isinstance(started, StartedRun)
            return replace(started, previous_recommendation=SNAPSHOTS[4],
                           recommendation_history=SNAPSHOTS[:5] if with_history else ())

    class Runner:
        def __init__(self) -> None:
            self.received: dict[str, Any] = {}

        async def run(self, **kwargs: Any) -> AgentRunSuccess:
            self.received = kwargs
            return AgentRunSuccess(run_id=kwargs['run_id'], answer='saved', model_steps=1,
                                   tool_calls=0)

    runner = Runner()
    result = await PersistentAgentChatService(runner, MemoryStore()).chat(
        context=context(), message='explain')
    assert result.answer == 'saved'
    assert runner.received['previous_recommendation'] == SNAPSHOTS[4]
    assert runner.received.get('recommendation_history', ()) == (
        SNAPSHOTS[:5] if with_history else ())
    assert ('recommendation_history' in runner.received) is with_history
