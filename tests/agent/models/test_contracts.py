import json
from collections.abc import Mapping
from typing import cast

import pytest
from pydantic import BaseModel, ValidationError

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelAnswer,
    ModelContinuation,
    ModelRequest,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.tools.contracts import (
    JsonObject,
    ToolCallRequest,
    ToolDefinition,
    ToolSuccess,
    to_json_object,
)


def tool_request(call_id: str = "call_001") -> ToolCallRequest:
    return ToolCallRequest(
        tool_call_id=call_id,
        name="get_order_status",
        arguments={"order_no": "10086"},
    )


def tool_definition() -> ToolDefinition:
    return ToolDefinition(
        name="get_order_status",
        description="Get the current customer's order status.",
        input_schema=to_json_object({"type": "object"}),
    )


@pytest.mark.parametrize(
    "model_type,payload",
    (
        (SystemMessage, {"type": "system", "content": "   "}),
        (UserMessage, {"type": "user", "content": "\n\t"}),
        (ModelAnswer, {"type": "answer", "content": " "}),
    ),
)
def test_text_contracts_reject_whitespace_only_content(
    model_type: type[SystemMessage] | type[UserMessage] | type[ModelAnswer],
    payload: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        model_type.model_validate(payload)


def test_all_public_model_contracts_reject_extra_fields() -> None:
    result = ToolSuccess(
        tool_call_id="call_001",
        tool_name="get_order_status",
        output={"status": "processing"},
    )
    instances: tuple[BaseModel, ...] = (
        SystemMessage(content="system"),
        UserMessage(content="user"),
        AssistantToolCallMessage(request=tool_request()),
        ToolResultMessage(result=result),
        ModelRequest(messages=(UserMessage(content="user"),)),
        ModelAnswer(content="answer"),
        ModelToolCall(request=tool_request()),
    )

    for instance in instances:
        payload = instance.model_dump(mode="python")
        payload["unexpected"] = True
        with pytest.raises(ValidationError):
            type(instance).model_validate(payload)


def test_model_request_is_immutable_and_preserves_typed_variants() -> None:
    request = tool_request()
    result = ToolSuccess(
        tool_call_id=request.tool_call_id,
        tool_name=request.name,
        output={"status": "processing"},
    )
    model_request = ModelRequest(
        messages=(
            SystemMessage(content="Use only supplied tools."),
            UserMessage(content="Where is order 10086?"),
            AssistantToolCallMessage(request=request),
            ToolResultMessage(result=result),
        ),
        tools=(tool_definition(),),
    )

    assert [message.type for message in model_request.messages] == [
        "system",
        "user",
        "assistant_tool_call",
        "tool_result",
    ]
    with pytest.raises(ValidationError):
        model_request.messages = ()
    with pytest.raises(AttributeError):
        cast(list[ToolDefinition], model_request.tools).append(tool_definition())


def test_model_tool_call_reuses_strict_tool_request_validation() -> None:
    with pytest.raises(ValidationError):
        ModelToolCall.model_validate(
            {
                "type": "tool_call",
                "request": {
                    "tool_call_id": "call_bad",
                    "name": "get_order_status",
                    "arguments": {"value": float("nan")},
                },
            }
        )


@pytest.mark.parametrize(
    "format",
    (
        " ",
        "OpenAI.responses.output.v1",
        "openai responses",
        "1openai.responses.output.v1",
        "a" * 65,
    ),
)
def test_model_continuation_rejects_invalid_format(format: str) -> None:
    with pytest.raises(ValidationError):
        ModelContinuation(format=format, items=({},))


@pytest.mark.parametrize("items", ((), tuple({"item": index} for index in range(129))))
def test_model_continuation_bounds_item_count(items: tuple[object, ...]) -> None:
    with pytest.raises(ValidationError):
        ModelContinuation(
            format="provider.output.v1",
            items=cast(tuple[JsonObject, ...], items),
        )


@pytest.mark.parametrize(
    "items",
    (
        (["not-an-object"],),
        ({"number": float("nan")},),
        ({"number": float("inf")},),
        ({"value": {"set": {"not-json"}}},),
    ),
)
def test_model_continuation_rejects_non_strict_json_objects(
    items: tuple[object, ...],
) -> None:
    with pytest.raises(ValidationError):
        ModelContinuation(
            format="provider.output.v1",
            items=cast(tuple[JsonObject, ...], items),
        )


def test_model_continuation_is_extra_forbid_deeply_immutable_and_json_serializable() -> None:
    continuation = ModelContinuation(
        format="provider.output.v1",
        items=cast(
            tuple[JsonObject, ...],
            ({"nested": {"values": [1, {"ok": True}]}},),
        ),
    )

    with pytest.raises(TypeError):
        continuation.items[0]["other"] = "value"  # type: ignore[index]
    with pytest.raises(TypeError):
        continuation.items[0]["nested"]["other"] = "value"  # type: ignore[index]
    nested = cast(Mapping[str, object], continuation.items[0]["nested"])
    values = cast(list[object], nested["values"])
    with pytest.raises(AttributeError):
        values.append(2)
    with pytest.raises(ValidationError):
        ModelContinuation.model_validate(
            {
                "format": "provider.output.v1",
                "items": [{}],
                "unexpected": True,
            }
        )

    assert json.loads(continuation.model_dump_json()) == {
        "format": "provider.output.v1",
        "items": [{"nested": {"values": [1, {"ok": True}]}}],
    }


def test_tool_call_and_assistant_message_preserve_optional_continuation() -> None:
    continuation = ModelContinuation(
        format="provider.output.v1",
        items=({"call_id": "call_001"},),
    )
    call = ModelToolCall(request=tool_request(), continuation=continuation)
    message = AssistantToolCallMessage(request=tool_request(), continuation=continuation)

    assert call.continuation == continuation
    assert message.continuation == continuation
    assert ModelToolCall(request=tool_request()).continuation is None
    assert AssistantToolCallMessage(request=tool_request()).continuation is None


@pytest.mark.parametrize("value", (1, "true", None))
def test_model_provider_error_retryable_must_be_exact_bool(value: object) -> None:
    with pytest.raises(TypeError, match="retryable must be a bool"):
        ModelProviderError(retryable=cast(bool, value))
