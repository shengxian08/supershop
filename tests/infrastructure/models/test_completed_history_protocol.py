import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    AssistantToolCallMessage,
    ModelMessage,
    ModelRequest,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OpenAIResponsesProtocolError,
    build_openai_responses_request,
)
from ecommerce_agent.tools.contracts import ToolSuccess
from tests.infrastructure.models.test_openai_responses_protocol import (
    _continuation,
    _tool_request,
)


def test_responses_maps_completed_text_then_new_tool_continuation_once() -> None:
    call = _tool_request()
    continuation = _continuation()
    result = ToolSuccess(tool_call_id=call.tool_call_id, tool_name=call.name, output={"ok": True})
    request = ModelRequest(messages=(
        SystemMessage(content="rules"), UserMessage(content="first question"),
        AssistantMessage(content="first answer"), UserMessage(content="next question"),
        AssistantToolCallMessage(request=call, continuation=continuation),
        ToolResultMessage(result=result),
    ))
    payload = build_openai_responses_request(request, model="test-model", max_output_tokens=100)
    assert payload["input"] == [
        {"role": "user", "content": [{"type": "input_text", "text": "first question"}]},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": [{"type": "input_text", "text": "next question"}]},
        *continuation.model_dump(mode="json")["items"],
        {"type": "function_call_output", "call_id": call.tool_call_id,
         "output": '{"output":{"ok":true},"status":"success",'
                   '"tool_call_id":"call_001","tool_name":"get_order_status"}'},
    ]
    assert payload["store"] is False
    assert "previous_response_id" not in payload


@pytest.mark.parametrize(
    "messages",
    [
        (AssistantMessage(content="orphan"), UserMessage(content="q")),
        (UserMessage(content="q"), AssistantMessage(content="a")),
        (UserMessage(content="q"), AssistantMessage(content="a"),
         AssistantMessage(content="another"), UserMessage(content="next")),
        (UserMessage(content="q"), AssistantMessage(content="a"),
         AssistantToolCallMessage(request=_tool_request(), continuation=_continuation())),
    ],
)
def test_responses_rejects_invalid_completed_message_order(
    messages: tuple[ModelMessage, ...],
) -> None:
    with pytest.raises(OpenAIResponsesProtocolError):
        build_openai_responses_request(
            ModelRequest(messages=messages), model="test", max_output_tokens=1,
        )
