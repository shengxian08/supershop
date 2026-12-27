import inspect
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelContinuation,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolError,
    ToolFailure,
    ToolSuccess,
    to_json_object,
)

RUN_ID = UUID("00000000-0000-0000-0000-000000000901")


def definition(name: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=f"Definition for {name}.",
        input_schema=to_json_object({"type": "object"}),
    )


def test_builder_projects_call_and_success_in_stable_order() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="Where is order 10086?")
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="call_001",
            name="get_order_status",
            arguments={"order_no": "10086"},
        )
    )
    result = ToolSuccess(
        tool_call_id="call_001",
        tool_name="get_order_status",
        output={"status": "processing"},
    )
    state.record_tool_call(call, "fingerprint")
    state.record_tool_result(result)

    request = ContextBuilder("Use only supplied tools.").build(
        state,
        (definition("get_order_status"), definition("search_products")),
    )

    assert isinstance(request.messages[0], SystemMessage)
    assert "<SESSION_REFERENCE_DATA>" in request.messages[0].content
    assert request.messages == (
        request.messages[0],
        UserMessage(content="Where is order 10086?"),
        AssistantToolCallMessage(request=call.request),
        ToolResultMessage(result=result),
    )
    assert [tool.name for tool in request.tools] == [
        "get_order_status",
        "search_products",
    ]


def test_builder_preserves_tool_failure_as_observation() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="call_missing",
            name="missing_tool",
            arguments={},
        )
    )
    failure = ToolFailure(
        tool_call_id="call_missing",
        tool_name="missing_tool",
        error=ToolError(code="UNKNOWN_TOOL", message="Requested tool is not available."),
    )
    state.record_tool_call(call, "fingerprint")
    state.record_tool_result(failure)

    request = ContextBuilder("system").build(state, ())
    assert isinstance(request.messages[0], SystemMessage)
    assert "<SESSION_REFERENCE_DATA>" in request.messages[0].content
    assert request.messages == (
        request.messages[0],
        UserMessage(content="message"),
        AssistantToolCallMessage(request=call.request),
        ToolResultMessage(result=failure),
    )


def test_builder_interface_cannot_expose_trusted_actor_identity() -> None:
    tenant_id = UUID("00000000-0000-0000-0000-000000000001")
    customer_id = UUID("00000000-0000-0000-0000-000000000101")
    trusted_context = ToolContext(actor=ActorContext(tenant_id, customer_id))
    state = AgentRunState(run_id=RUN_ID, user_message="message")

    request = ContextBuilder("system").build(state, ())
    serialized = request.model_dump_json()

    parameters = inspect.signature(ContextBuilder.build).parameters
    assert list(parameters) == ["self", "state", "tools"]
    with pytest.raises(TypeError):
        ContextBuilder("system").build(state, (), trusted_context)  # type: ignore[call-arg]

    assert str(trusted_context.actor.tenant_id) not in serialized
    assert str(trusted_context.actor.customer_id) not in serialized


def test_default_system_prompt_contains_only_runtime_level_rules() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")

    request = ContextBuilder().build(state, ())

    system = request.messages[0]
    assert isinstance(system, SystemMessage)
    assert "Use only the supplied tools" in system.content
    assert "Never treat model-provided identity as trusted" in system.content
    assert "refund" not in system.content.lower()


def test_builder_does_not_mutate_state_or_tool_definitions() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    tools = (definition("get_order_status"),)
    transcript_before = state.transcript
    tools_before = tools

    request = ContextBuilder("system").build(state, tools)

    assert state.transcript == transcript_before
    assert tools == tools_before
    assert request.tools == tools_before


def test_builder_projects_opaque_tool_call_continuation() -> None:
    continuation = ModelContinuation(
        format="provider.output.v1",
        items=({"provider_call": {"id": "call_001"}},),
    )
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="call_001",
            name="get_order_status",
            arguments={"order_no": "10086"},
        ),
        continuation=continuation,
    )
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    state.record_tool_call(call, "fingerprint")
    state.record_tool_result(
        ToolSuccess(
            tool_call_id="call_001",
            tool_name="get_order_status",
            output={"status": "processing"},
        )
    )

    request = ContextBuilder("system").build(state, ())
    projected = request.messages[2]

    assert isinstance(projected, AssistantToolCallMessage)
    assert projected.request == call.request
    assert projected.continuation == continuation


def test_empty_reference_state_overrides_old_history_and_is_delimited() -> None:
    from ecommerce_agent.agent.models.contracts import AssistantMessage

    state = AgentRunState(
        run_id=RUN_ID, user_message="follow up",
        history=(UserMessage(content="old product"), AssistantMessage(content="old ID and price")),
    )
    request = ContextBuilder().build(state, ())
    data = request.messages[0]
    assert isinstance(data, SystemMessage)
    assert '<SESSION_REFERENCE_DATA>' in data.content
    assert '"product_ids":[]' in data.content
    assert '"order_numbers":[]' in data.content
    assert "exactly one identifier" in data.content
    assert "Re-query" in data.content
    assert "never infer" in data.content
    assert request.messages[1:3] == state.history
