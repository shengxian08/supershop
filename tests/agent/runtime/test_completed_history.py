from typing import cast
from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ConversationMessage,
    ModelAnswer,
    ModelRequest,
    ModelToolCall,
    SystemMessage,
    UserMessage,
    validate_completed_history,
)
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry


def history() -> tuple[ConversationMessage, ...]:
    return (UserMessage(content="查询订单"), AssistantMessage(content="订单正在配送"))


def test_completed_history_projects_between_system_and_current_user() -> None:
    prior = history()
    state = AgentRunState(run_id=uuid4(), user_message="预计何时送达?", history=prior)
    request = ContextBuilder("system rules").build(state, ())
    assert request.messages == (
        request.messages[0], *prior, UserMessage(content="预计何时送达?")
    )
    assert state.transcript == ()
    assert state.history == prior
    assert ModelRequest.model_validate_json(request.model_dump_json()) == request


@pytest.mark.parametrize(
    "invalid",
    [
        (UserMessage(content="unanswered"),),
        (AssistantMessage(content="answer"), UserMessage(content="question")),
        (UserMessage(content="one"), UserMessage(content="two")),
        (SystemMessage(content="identity injection"), AssistantMessage(content="answer")),
        (UserMessage(content="x"), AssistantMessage(content="x")) * 11,
        (UserMessage(content="x" * 32_001), AssistantMessage(content="ok")),
        (UserMessage(content="ok"), AssistantMessage(content="x" * 32_769)),
        (UserMessage(content="汉" * 8_000), AssistantMessage(content="字" * 10_000)) * 3,
        (UserMessage.model_construct(content="private-\ud800"), AssistantMessage(content="ok")),
    ],
)
def test_history_rejects_partial_protocol_identity_or_size_overflow(invalid: object) -> None:
    with pytest.raises(ValueError, match="Invalid completed conversation history") as caught:
        validate_completed_history(cast(tuple[ConversationMessage, ...], invalid))
    assert "identity injection" not in str(caught.value)
    assert "private-" not in str(caught.value)


def test_empty_and_boundary_sized_history_remain_immutable() -> None:
    assert validate_completed_history(()) == ()
    prior = (UserMessage(content="x" * 32_000), AssistantMessage(content="x" * 32_768))
    assert validate_completed_history(prior) == prior
    assert validate_completed_history(history() * 10) == history() * 10


@pytest.mark.asyncio
async def test_runtime_keeps_history_across_tool_steps_without_replaying_old_tools() -> None:
    provider = ScriptedModelProvider((
        ModelToolCall(request=ToolCallRequest(name="unavailable", tool_call_id="new_call")),
        ModelAnswer(content="新的回答"),
    ))
    runtime = AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder("system"),
        tool_executor=ToolExecutor(ToolRegistry(), ToolExecutorOptions(1, 4_096)),
        options=AgentRuntimeOptions(3, 1, 5, 2, 32_768),
    )
    run_id = uuid4()
    result = await runtime.run(
        run_id=run_id, user_message="后续问题", history=history(),
        tool_context=ToolContext(ActorContext(uuid4(), uuid4())),
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.run_id == run_id
    assert result.answer == "新的回答"
    assert result.model_steps == 2 and result.tool_calls == 1
    assert len(provider.requests) == 2
    for request in provider.requests:
        assert request.messages[1:3] == history()
        assert request.messages[3] == UserMessage(content="后续问题")
    assert len(provider.requests[0].messages) == 4
    assert len(provider.requests[1].messages) == 6
