from collections.abc import Mapping
from typing import cast

import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelContinuation,
    ModelRequest,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OPENAI_RESPONSES_CONTINUATION_FORMAT,
    OpenAIResponsesProtocolError,
    build_openai_responses_request,
    decode_openai_responses_body,
    parse_openai_responses_response,
)
from ecommerce_agent.tools.contracts import (
    JsonObject,
    JsonValue,
    ToolCallRequest,
    ToolDefinition,
    ToolError,
    ToolFailure,
    ToolSuccess,
    to_json_object,
    to_mutable_json_object,
)


def _tool_definition() -> ToolDefinition:
    return ToolDefinition(
        name="get_order_status",
        description="Get the current customer's order status.",
        input_schema=cast(
            JsonObject,
            {
                "type": "object",
                "properties": {"order_no": {"type": "string"}},
                "required": ["order_no"],
                "additionalProperties": False,
            },
        ),
        read_only=True,
    )


def _tool_request() -> ToolCallRequest:
    return ToolCallRequest(
        tool_call_id="call_001",
        name="get_order_status",
        arguments={"order_no": "10086"},
    )


def _continuation(
    *,
    call_id: str = "call_001",
    name: str = "get_order_status",
    arguments: str = '{"order_no":"10086"}',
) -> ModelContinuation:
    return ModelContinuation(
        format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
        items=cast(
            tuple[JsonObject, ...],
            (
                {
                    "type": "reasoning",
                    "id": "rs_001",
                    "summary": [],
                    "encrypted_content": "opaque",
                    "status": "completed",
                },
                {
                    "type": "function_call",
                    "id": "fc_001",
                    "call_id": call_id,
                    "name": name,
                    "arguments": arguments,
                    "status": "completed",
                },
            ),
        ),
    )


def test_build_request_maps_system_user_tools_and_exact_fixed_fields() -> None:
    request = ModelRequest(
        messages=(
            SystemMessage(content="Use only supplied tools."),
            UserMessage(content="Where is order 10086?"),
        ),
        tools=(_tool_definition(),),
    )

    payload = build_openai_responses_request(
        request,
        model="gpt-test",
        max_output_tokens=4096,
    )

    assert payload == {
        "model": "gpt-test",
        "instructions": "Use only supplied tools.",
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Where is order 10086?"}
                ],
            }
        ],
        "tools": [
            {
                "type": "function",
                "name": "get_order_status",
                "description": "Get the current customer's order status.",
                "parameters": {
                    "type": "object",
                    "properties": {"order_no": {"type": "string"}},
                    "required": ["order_no"],
                    "additionalProperties": False,
                },
                "strict": True,
            }
        ],
        "tool_choice": "auto",
        "parallel_tool_calls": False,
        "store": False,
        "include": ["reasoning.encrypted_content"],
        "truncation": "disabled",
        "max_output_tokens": 4096,
    }


def test_build_request_replays_matching_continuation_once_then_complete_tool_result() -> None:
    call = _tool_request()
    result = ToolSuccess(
        tool_call_id=call.tool_call_id,
        tool_name=call.name,
        output=cast(JsonObject, {"status": "processing", "events": ["paid", "packed"]}),
    )
    request = ModelRequest(
        messages=(
            SystemMessage(content="Use only supplied tools."),
            UserMessage(content="Where is order 10086?"),
            AssistantToolCallMessage(
                request=call,
                continuation=_continuation(),
            ),
            ToolResultMessage(result=result),
        ),
        tools=(_tool_definition(),),
    )

    payload = build_openai_responses_request(
        request,
        model="gpt-test",
        max_output_tokens=512,
    )

    assert payload["input"] == [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": "Where is order 10086?"}
            ],
        },
        {
            "type": "reasoning",
            "id": "rs_001",
            "summary": [],
            "encrypted_content": "opaque",
            "status": "completed",
        },
        {
            "type": "function_call",
            "id": "fc_001",
            "call_id": "call_001",
            "name": "get_order_status",
            "arguments": '{"order_no":"10086"}',
            "status": "completed",
        },
        {
            "type": "function_call_output",
            "call_id": "call_001",
            "output": (
                '{"output":{"events":["paid","packed"],"status":"processing"},'
                '"status":"success","tool_call_id":"call_001",'
                '"tool_name":"get_order_status"}'
            ),
        },
    ]
    assert payload["max_output_tokens"] == 512


@pytest.mark.parametrize(
    "continuation",
    (
        ModelContinuation(format="other.provider.v1", items=({"type": "function_call"},)),
        _continuation(call_id="call_other"),
        _continuation(name="other_tool"),
        _continuation(arguments='{"order_no":"different"}'),
    ),
)
def test_build_request_rejects_unsupported_or_mismatching_continuation(
    continuation: ModelContinuation,
) -> None:
    call = _tool_request()
    request = ModelRequest(
        messages=(
            UserMessage(content="Where is order 10086?"),
            AssistantToolCallMessage(request=call, continuation=continuation),
            ToolResultMessage(
                result=ToolSuccess(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    output={"status": "processing"},
                )
            ),
        )
    )

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        build_openai_responses_request(request, model="gpt-test", max_output_tokens=1)

    assert str(raised.value) == "Invalid OpenAI Responses protocol payload."


def test_build_request_rejects_non_alternating_or_nonleading_system_messages() -> None:
    call = _tool_request()
    invalid_requests = (
        ModelRequest(
            messages=(
                UserMessage(content="Where is order 10086?"),
                SystemMessage(content="Late instruction."),
            )
        ),
        ModelRequest(
            messages=(
                UserMessage(content="Where is order 10086?"),
                ToolResultMessage(
                    result=ToolSuccess(
                        tool_call_id=call.tool_call_id,
                        tool_name=call.name,
                        output={"status": "processing"},
                    )
                ),
            )
        ),
        ModelRequest(
            messages=(
                UserMessage(content="Where is order 10086?"),
                AssistantToolCallMessage(request=call, continuation=_continuation()),
            )
        ),
    )

    for request in invalid_requests:
        with pytest.raises(OpenAIResponsesProtocolError):
            build_openai_responses_request(request, model="gpt-test", max_output_tokens=1)


def _completed_response(*output: JsonObject) -> JsonObject:
    return cast(JsonObject, {"object": "response", "status": "completed", "output": list(output)})


def _assistant_message(*content: JsonObject) -> JsonObject:
    normalized_content: list[dict[str, JsonValue]] = []
    for part in content:
        normalized_part = dict(part)
        if normalized_part.get("type") == "output_text":
            normalized_part.setdefault("annotations", cast(JsonValue, []))
        normalized_content.append(normalized_part)
    return cast(
        JsonObject,
        {
            "type": "message",
            "id": "msg_001",
            "role": "assistant",
            "status": "completed",
            "content": normalized_content,
        },
    )


def _function_call(
    *,
    call_id: str = "call_001",
    name: str = "get_order_status",
    arguments: str = '{"order_no":"10086"}',
    status: str = "completed",
    namespace: str | None = None,
) -> JsonObject:
    function_call: dict[str, JsonValue] = {
        "type": "function_call",
        "id": "fc_001",
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
        "status": status,
    }
    if namespace is not None:
        function_call["namespace"] = namespace
    return cast(JsonObject, function_call)


def _request_replaying(*items: JsonObject) -> ModelRequest:
    call = _tool_request()
    return ModelRequest(
        messages=(
            UserMessage(content="Where is order 10086?"),
            AssistantToolCallMessage(
                request=call,
                continuation=ModelContinuation(
                    format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
                    items=items,
                ),
            ),
            ToolResultMessage(
                result=ToolSuccess(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    output={"status": "processing"},
                )
            ),
        )
    )


def _nested_array_json(depth: int) -> str:
    return '{"value":' + ("[" * depth) + "0" + ("]" * depth) + "}"


def _nested_value(depth: int) -> object:
    value: object = 0
    for _ in range(depth):
        value = [value]
    return value


def test_decode_body_rejects_malformed_duplicate_nonfinite_or_non_object_json() -> None:
    invalid_bodies = (
        b"\xff",
        b"{",
        b'{"outer":{"key":1,"key":2}}',
        b'{"number":NaN}',
        b'{"number":Infinity}',
        b'{"number":-Infinity}',
        b"[]",
    )

    for body in invalid_bodies:
        with pytest.raises(OpenAIResponsesProtocolError) as raised:
            decode_openai_responses_body(body)

        assert str(raised.value) == "Invalid OpenAI Responses protocol payload."
        assert raised.value.category == "invalid_json"


def test_decode_body_rejects_escaped_lone_unicode_surrogates() -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        decode_openai_responses_body(b'{"text":"\\ud800"}')

    assert raised.value.category == "invalid_json"


def test_decode_body_returns_a_strict_json_object() -> None:
    decoded = decode_openai_responses_body(
        b'{"status":"completed","output":[{"type":"message"}]}'
    )

    assert to_mutable_json_object(decoded) == {
        "status": "completed",
        "output": [{"type": "message"}],
    }
    with pytest.raises(TypeError):
        decoded["other"] = "value"  # type: ignore[index]


def test_parse_response_joins_ordered_output_text_into_an_answer() -> None:
    response = parse_openai_responses_response(
        _completed_response(
            _assistant_message(
                {"type": "output_text", "text": "Your order is "},
                {"type": "output_text", "text": "processing."},
            )
        )
    )

    assert response.type == "answer"
    assert response.content == "Your order is processing."


def test_parse_response_returns_refusal_as_an_answer() -> None:
    response = parse_openai_responses_response(
        _completed_response(
            _assistant_message(
                {"type": "refusal", "refusal": "I cannot help with that."}
            )
        )
    )

    assert response.type == "answer"
    assert response.content == "I cannot help with that."


def test_parse_response_preserves_reasoning_and_preamble_with_one_tool_call() -> None:
    reasoning = cast(
        JsonObject,
        {
            "type": "reasoning",
            "id": "rs_001",
            "summary": [],
            "encrypted_content": "opaque",
            "status": "completed",
        },
    )
    preamble = _assistant_message(
        {"type": "output_text", "text": "I will look that up."}
    )
    function_call = _function_call()
    response = parse_openai_responses_response(
        _completed_response(reasoning, preamble, function_call)
    )

    assert response.type == "tool_call"
    assert response.request.tool_call_id == "call_001"
    assert response.request.name == "get_order_status"
    assert response.request.arguments == {"order_no": "10086"}
    assert response.continuation is not None
    assert response.continuation.format == OPENAI_RESPONSES_CONTINUATION_FORMAT
    assert tuple(
        to_mutable_json_object(item) for item in response.continuation.items
    ) == (reasoning, preamble, function_call)


def test_deepseek_parallel_calls_replay_only_the_first_tool_call() -> None:
    first = _function_call()
    second = cast(
        JsonObject,
        {
            **_function_call(call_id="call_002", arguments='{"order_no":"10087"}'),
            "id": "fc_002",
        },
    )
    response = parse_openai_responses_response(
        _completed_response(first, second),
        serialize_parallel_tool_calls=True,
    )

    assert response.type == "tool_call"
    assert response.request.tool_call_id == "call_001"
    assert response.continuation is not None
    assert len(response.continuation.items) == 1
    assert response.continuation.items[0]["call_id"] == "call_001"
    replay = build_openai_responses_request(
        _request_replaying(*response.continuation.items),
        model="deepseek-flash",
        max_output_tokens=512,
    )
    items = replay["input"]
    assert isinstance(items, list)
    call_ids: list[str] = []
    for item in items:
        if not isinstance(item, Mapping) or "call_id" not in item:
            continue
        call_id = item["call_id"]
        assert isinstance(call_id, str)
        call_ids.append(call_id)
    assert call_ids == ["call_001", "call_001"]


def test_deepseek_parallel_calls_still_validate_discarded_calls() -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(
            _completed_response(
                _function_call(), _function_call(call_id="call_002", arguments="[]")
            ),
            serialize_parallel_tool_calls=True,
        )

    assert raised.value.category == "invalid_response"


def test_parse_response_accepts_an_optional_function_call_provider_item_id() -> None:
    idless_function_call = cast(
        JsonObject,
        {
            "type": "function_call",
            "call_id": "call_001",
            "name": "get_order_status",
            "arguments": '{"order_no":"10086"}',
            "status": "completed",
        },
    )

    response = parse_openai_responses_response(_completed_response(idless_function_call))

    assert response.type == "tool_call"
    assert response.request.tool_call_id == "call_001"


def test_parse_response_accepts_required_empty_annotations_and_reasoning_summary() -> None:
    reasoning = cast(
        JsonObject,
        {"type": "reasoning", "id": "rs_001", "summary": []},
    )
    response = parse_openai_responses_response(
        _completed_response(
            reasoning,
            _assistant_message({"type": "output_text", "text": "Looking up."}),
            _function_call(),
        )
    )

    assert response.type == "tool_call"
    assert response.continuation is not None
    assert response.continuation.items[0]["summary"] == ()
    content = response.continuation.items[1]["content"]
    assert isinstance(content, tuple)
    assert isinstance(content[0], Mapping)
    assert content[0]["annotations"] == ()


@pytest.mark.parametrize(
    "item",
    (
        cast(
            JsonObject,
            {
                "type": "message",
                "id": "msg_001",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Text."}],
            },
        ),
        cast(
            JsonObject,
            {"type": "reasoning", "id": "rs_001", "status": "completed"},
        ),
    ),
)
def test_parse_response_rejects_missing_current_required_item_fields(
    item: JsonObject,
) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(item, _function_call()))

    assert raised.value.category == "invalid_response"


@pytest.mark.parametrize(
    "item",
    (
        cast(
            JsonObject,
            {
                "type": "message",
                "id": "msg_001",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Text."}],
            },
        ),
        cast(
            JsonObject,
            {"type": "reasoning", "id": "rs_001", "status": "completed"},
        ),
    ),
)
def test_build_request_rejects_missing_current_required_item_fields_before_replay(
    item: JsonObject,
) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        build_openai_responses_request(
            _request_replaying(item, _function_call()),
            model="gpt-test",
            max_output_tokens=1,
        )

    assert raised.value.category == "invalid_request"


def test_parse_response_accepts_absent_function_call_namespace() -> None:
    response = parse_openai_responses_response(_completed_response(_function_call()))

    assert response.type == "tool_call"
    assert response.continuation is not None
    assert "namespace" not in response.continuation.items[0]


def test_parse_response_retains_and_build_request_replays_function_call_namespace() -> None:
    response = parse_openai_responses_response(
        _completed_response(_function_call(namespace="shopping.orders"))
    )

    assert response.type == "tool_call"
    assert response.continuation is not None
    assert response.continuation.items[0]["namespace"] == "shopping.orders"
    payload = build_openai_responses_request(
        _request_replaying(*response.continuation.items),
        model="gpt-test",
        max_output_tokens=1,
    )
    input_items = payload["input"]
    assert isinstance(input_items, list)
    assert isinstance(input_items[1], Mapping)
    assert input_items[1]["namespace"] == "shopping.orders"


@pytest.mark.parametrize("namespace", ("", 1))
def test_function_call_namespace_rejects_blank_or_non_string_by_operation(
    namespace: JsonValue,
) -> None:
    function_call = dict(_function_call())
    function_call["namespace"] = namespace

    with pytest.raises(OpenAIResponsesProtocolError) as parsed:
        parse_openai_responses_response(_completed_response(function_call))

    assert parsed.value.category == "invalid_response"
    with pytest.raises(OpenAIResponsesProtocolError) as replayed:
        build_openai_responses_request(
            _request_replaying(function_call),
            model="gpt-test",
            max_output_tokens=1,
        )

    assert replayed.value.category == "invalid_request"


@pytest.mark.parametrize("phase", ("commentary", "final_answer"))
def test_parse_response_accepts_current_assistant_message_phases(phase: str) -> None:
    message = dict(_assistant_message({"type": "output_text", "text": "Text."}))
    message["phase"] = phase

    response = parse_openai_responses_response(_completed_response(message))

    assert response.type == "answer"


@pytest.mark.parametrize("phase", ("analysis", "other", ""))
def test_parse_response_rejects_unknown_or_blank_assistant_message_phase(
    phase: str,
) -> None:
    message = dict(_assistant_message({"type": "output_text", "text": "Text."}))
    message["phase"] = phase

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(message))

    assert raised.value.category == "invalid_response"


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("status", cast(JsonValue, {})),
        ("status", cast(JsonValue, [{}])),
        ("phase", cast(JsonValue, {})),
        ("phase", cast(JsonValue, [{}])),
    ),
)
def test_parse_response_rejects_non_string_optional_status_or_phase(
    field: str,
    value: JsonValue,
) -> None:
    if field == "status":
        item = cast(
            JsonObject,
            {"type": "reasoning", "id": "rs_test", "summary": [], "status": value},
        )
    else:
        item = dict(_assistant_message({"type": "output_text", "text": "answer"}))
        item["phase"] = value

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(item))

    assert raised.value.category == "invalid_response"


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("status", cast(JsonValue, {})),
        ("status", cast(JsonValue, [{}])),
        ("phase", cast(JsonValue, {})),
        ("phase", cast(JsonValue, [{}])),
    ),
)
def test_build_request_replay_rejects_non_string_optional_status_or_phase(
    field: str,
    value: JsonValue,
) -> None:
    if field == "status":
        item = cast(
            JsonObject,
            {"type": "reasoning", "id": "rs_test", "summary": [], "status": value},
        )
    else:
        item = dict(_assistant_message({"type": "output_text", "text": "answer"}))
        item["phase"] = value

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        build_openai_responses_request(
            _request_replaying(item, _function_call()),
            model="gpt-test",
            max_output_tokens=1,
        )

    assert raised.value.category == "invalid_request"


def test_parse_response_requires_a_nonblank_assistant_message_provider_id() -> None:
    message = dict(_assistant_message({"type": "output_text", "text": "Text."}))
    del message["id"]

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(message))

    assert raised.value.category == "invalid_response"


def test_parse_response_retains_an_assistant_phase_with_a_function_call() -> None:
    message = dict(_assistant_message({"type": "output_text", "text": "Looking up."}))
    message["phase"] = "commentary"
    response = parse_openai_responses_response(
        _completed_response(message, _function_call())
    )

    assert response.type == "tool_call"
    assert response.continuation is not None
    assert response.continuation.items[0]["phase"] == "commentary"


def _valid_logprobs() -> list[object]:
    return [
        {
            "token": "order",
            "bytes": [111, 114, 100, 101, 114],
            "logprob": -0.25,
            "top_logprobs": [
                {"token": "order", "bytes": [111], "logprob": -0.25}
            ],
        }
    ]


def test_parse_response_accepts_and_retains_shape_checked_output_text_logprobs() -> None:
    message = dict(_assistant_message(
        cast(
            JsonObject,
            {
                "type": "output_text",
                "text": "Text.",
                "logprobs": _valid_logprobs(),
            },
        )
    ))
    response = parse_openai_responses_response(
        _completed_response(message, _function_call())
    )

    assert response.type == "tool_call"
    assert response.continuation is not None
    retained_part = response.continuation.items[0]["content"]
    assert isinstance(retained_part, tuple)
    assert isinstance(retained_part[0], Mapping)
    assert to_mutable_json_object(retained_part[0])["logprobs"] == _valid_logprobs()


@pytest.mark.parametrize(
    "logprobs",
    (
        "not-an-array",
        [{"token": "order", "bytes": [], "logprob": "bad", "top_logprobs": []}],
        [{"token": "order", "bytes": [True], "logprob": 0, "top_logprobs": []}],
        [{"token": "order", "bytes": [], "logprob": 0, "top_logprobs": [{}]}],
        [{"token": "order", "bytes": [], "logprob": float("inf"), "top_logprobs": []}],
    ),
)
def test_parse_response_rejects_malformed_output_text_logprobs(logprobs: object) -> None:
    message = _assistant_message(
        cast(
            JsonObject,
            {"type": "output_text", "text": "Text.", "logprobs": logprobs},
        )
    )

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(message))

    assert raised.value.category == "invalid_response"


@pytest.mark.parametrize(
    "caller",
    (
        {"type": "direct"},
        {"type": "program", "caller_id": "program_001"},
    ),
)
def test_parse_response_accepts_current_function_call_caller_shapes(
    caller: JsonValue,
) -> None:
    function_call = dict(_function_call())
    function_call["caller"] = caller

    response = parse_openai_responses_response(_completed_response(function_call))

    assert response.type == "tool_call"


@pytest.mark.parametrize(
    "caller",
    (
        "direct",
        {"type": "program"},
        {"type": "program", "caller_id": 1},
        {"type": "direct", "caller_id": "unexpected"},
        {"type": "other"},
    ),
)
def test_parse_response_rejects_malformed_function_call_caller_shapes(
    caller: JsonValue,
) -> None:
    function_call = dict(_function_call())
    function_call["caller"] = caller

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(function_call))

    assert raised.value.category == "invalid_response"


@pytest.mark.parametrize(
    "item",
    (
        cast(
            JsonObject,
            {
                "type": "message",
                "id": "msg_001",
                "role": "assistant",
                "status": "completed",
                "phase": "invalid",
                "content": [{"type": "output_text", "text": "Text."}],
            },
        ),
        cast(
            JsonObject,
            {
                "type": "function_call",
                "call_id": "call_001",
                "name": "get_order_status",
                "arguments": "{}",
                "status": "completed",
                "caller": {"type": "program"},
            },
        ),
        cast(
            JsonObject,
            {
                "type": "message",
                "id": "msg_001",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {
                        "type": "output_text",
                        "text": "Text.",
                        "logprobs": "not-an-array",
                    }
                ],
            },
        ),
        cast(
            JsonObject,
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Text."}],
            },
        ),
    ),
)
def test_build_request_rejects_malformed_known_continuation_fields_before_replay(
    item: JsonObject,
) -> None:
    call = _tool_request()
    continuation_items = (item, _function_call()) if item["type"] == "message" else (item,)
    request = ModelRequest(
        messages=(
            UserMessage(content="Where is order 10086?"),
            AssistantToolCallMessage(
                request=call,
                continuation=ModelContinuation(
                    format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
                    items=cast(tuple[JsonObject, ...], continuation_items),
                ),
            ),
            ToolResultMessage(
                result=ToolSuccess(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    output={"status": "processing"},
                )
            ),
        )
    )

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        build_openai_responses_request(request, model="gpt-test", max_output_tokens=1)

    assert raised.value.category == "invalid_request"


def test_parse_response_marks_malformed_function_arguments_as_invalid_response() -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(_function_call(arguments="[]")))

    assert raised.value.category == "invalid_response"


def test_build_request_replays_a_function_call_without_an_optional_provider_item_id() -> None:
    call = _tool_request()
    idless_function_call = cast(
        JsonObject,
        {
            "type": "function_call",
            "call_id": call.tool_call_id,
            "name": call.name,
            "arguments": '{"order_no":"10086"}',
            "status": "completed",
        },
    )
    request = ModelRequest(
        messages=(
            UserMessage(content="Where is order 10086?"),
            AssistantToolCallMessage(
                request=call,
                continuation=ModelContinuation(
                    format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
                    items=(idless_function_call,),
                ),
            ),
            ToolResultMessage(
                result=ToolSuccess(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    output={"status": "processing"},
                )
            ),
        )
    )

    payload = build_openai_responses_request(request, model="gpt-test", max_output_tokens=1)

    input_items = payload["input"]
    assert isinstance(input_items, list)
    assert input_items[1] == idless_function_call


def test_decode_body_translates_deep_small_json_recursion_to_sanitized_error() -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        decode_openai_responses_body(_nested_array_json(500).encode("utf-8"))

    assert raised.value.category == "invalid_json"


def test_parse_response_translates_deep_function_arguments_recursion_to_sanitized_error() -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(
            _completed_response(_function_call(arguments=_nested_array_json(500)))
        )

    assert raised.value.category == "invalid_response"


def test_build_request_translates_deep_continuation_recursion_to_sanitized_error() -> None:
    call = _tool_request()
    continuation = ModelContinuation.model_construct(
        format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
        items=cast(
            tuple[JsonObject, ...],
            (
                {
                    "type": "reasoning",
                    "id": "rs_001",
                    "summary": _nested_value(500),
                    "status": "completed",
                },
                {
                    "type": "function_call",
                    "call_id": call.tool_call_id,
                    "name": call.name,
                    "arguments": '{"order_no":"10086"}',
                    "status": "completed",
                },
            ),
        ),
    )
    assistant_message = AssistantToolCallMessage.model_construct(
        request=call,
        continuation=continuation,
    )
    request = ModelRequest.model_construct(
        messages=(UserMessage(content="Where is order 10086?"), assistant_message),
        tools=(),
    )

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        build_openai_responses_request(request, model="gpt-test", max_output_tokens=1)

    assert raised.value.category == "invalid_request"


@pytest.mark.parametrize(
    "payload",
    (
        _completed_response(_function_call(), _function_call(call_id="call_002")),
        _completed_response(
            _assistant_message({"type": "refusal", "refusal": "No."}),
            _function_call(),
        ),
        _completed_response(
            _assistant_message(
                {"type": "output_text", "text": "Text."},
                {"type": "refusal", "refusal": "No."},
            )
        ),
        _completed_response({"type": "web_search_call", "status": "completed"}),
        cast(JsonObject, {"object": "response", "status": "queued", "output": []}),
        _completed_response(
            _assistant_message({"type": "output_text", "text": " \n\t "})
        ),
        _completed_response(_function_call(arguments="[]")),
        _completed_response(_function_call(arguments='{"key":1,"key":2}')),
        _completed_response(_function_call(arguments='{"key":NaN}')),
        _completed_response(_function_call(status="in_progress")),
        _completed_response(_function_call(call_id="")),
        _completed_response(_function_call(name="")),
    ),
)
def test_parse_response_rejects_unsupported_or_invalid_completed_output(
    payload: JsonObject,
) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(payload)

    assert str(raised.value) == "Invalid OpenAI Responses protocol payload."
    assert raised.value.category in {"invalid_response", "invalid_json"}


def test_decode_body_accepts_a_valid_surrogate_pair_and_rejects_a_lone_low_surrogate() -> None:
    decoded = decode_openai_responses_body(b'{"text":"\\ud83d\\ude00"}')

    assert to_mutable_json_object(decoded) == {"text": "😀"}
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        decode_openai_responses_body(b'{"text":"\\udc00"}')

    assert raised.value.category == "invalid_json"


def test_build_request_serializes_the_complete_tool_failure_model() -> None:
    call = _tool_request()
    request = ModelRequest(
        messages=(
            UserMessage(content="Where is order 10086?"),
            AssistantToolCallMessage(request=call, continuation=_continuation()),
            ToolResultMessage(
                result=ToolFailure(
                    tool_call_id=call.tool_call_id,
                    tool_name=call.name,
                    error=ToolError(
                        code="ORDER_NOT_FOUND",
                        message="Order was not found.",
                    ),
                )
            ),
        )
    )

    payload = build_openai_responses_request(request, model="gpt-test", max_output_tokens=1)

    input_items = payload["input"]
    assert isinstance(input_items, list)
    assert input_items[-1] == {
        "type": "function_call_output",
        "call_id": "call_001",
        "output": (
            '{"error":{"code":"ORDER_NOT_FOUND","issues":[],"message":'
            '"Order was not found.","retryable":false},"status":"error",'
            '"tool_call_id":"call_001","tool_name":"get_order_status"}'
        ),
    }


def test_parse_response_accepts_optional_reasoning_status_and_valid_annotations() -> None:
    reasoning = cast(
        JsonObject,
        {
            "type": "reasoning",
            "id": "rs_001",
            "summary": [{"type": "summary_text", "text": "Need order status."}],
            "content": [{"type": "reasoning_text", "text": "Call tool."}],
            "encrypted_content": "opaque",
        },
    )
    annotated_text = _assistant_message(
        cast(
            JsonObject,
            {
            "type": "output_text",
            "text": "I will look that up.",
            "annotations": [
                {
                    "type": "url_citation",
                    "start_index": 0,
                    "end_index": 1,
                    "title": "Source",
                    "url": "https://example.test/source",
                }
            ],
            },
        )
    )

    response = parse_openai_responses_response(
        _completed_response(reasoning, annotated_text, _function_call())
    )

    assert response.type == "tool_call"


def test_parse_response_accepts_current_file_path_and_container_citation_shapes() -> None:
    message = _assistant_message(
        cast(
            JsonObject,
            {
                "type": "output_text",
                "text": "Generated files are ready.",
                "annotations": [
                    {"type": "file_path", "file_id": "file_001", "index": 0},
                    {
                        "type": "container_file_citation",
                        "container_id": "cntr_001",
                        "file_id": "file_002",
                        "filename": "report.csv",
                        "start_index": 0,
                        "end_index": 7,
                    },
                ],
            },
        )
    )

    response = parse_openai_responses_response(_completed_response(message))

    assert response.type == "answer"


def test_parse_response_rejects_incomplete_container_file_citation() -> None:
    message = _assistant_message(
        cast(
            JsonObject,
            {
                "type": "output_text",
                "text": "Generated file.",
                "annotations": [
                    {
                        "type": "container_file_citation",
                        "file_id": "file_002",
                    }
                ],
            },
        )
    )

    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(message))

    assert raised.value.category == "invalid_response"


@pytest.mark.parametrize(
    "item",
    (
        _assistant_message(
            {"type": "output_text", "text": "Text.", "annotations": "bad"}
        ),
        _assistant_message(
            cast(
                JsonObject,
                {
                "type": "output_text",
                "text": "Text.",
                "annotations": [{"type": "url_citation", "url": 1}],
                },
            )
        ),
        cast(
            JsonObject,
            {
                "type": "reasoning",
                "id": "rs_001",
                "summary": [{"type": "summary_text", "text": 1}],
            },
        ),
        cast(
            JsonObject,
            {
                "type": "function_call",
                "call_id": "call_001",
                "name": "get_order_status",
                "arguments": "{}",
                "status": "completed",
                "caller": 1,
            },
        ),
    ),
)
def test_parse_response_rejects_malformed_known_supported_item_fields(
    item: JsonObject,
) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_completed_response(item))

    assert raised.value.category == "invalid_response"


def test_parse_response_accepts_128_output_items_and_rejects_129() -> None:
    items = tuple(
        _assistant_message({"type": "output_text", "text": "x"}) for _ in range(128)
    )

    accepted = parse_openai_responses_response(_completed_response(*items))

    assert accepted.type == "answer"
    assert accepted.content == "x" * 128
    with pytest.raises(OpenAIResponsesProtocolError):
        parse_openai_responses_response(_completed_response(*items, items[0]))


def test_optional_task_tool_schema_is_closed_and_fully_required_for_strict_provider() -> None:
    from ecommerce_agent.commerce.shopping import ProductFilter

    original = ProductFilter.model_json_schema()
    tool = ToolDefinition(
        name="search_products_filtered",
        description="Synthetic filter",
        input_schema=to_json_object(original),
        read_only=True,
    )
    request = ModelRequest(
        messages=(SystemMessage(content="safe"), UserMessage(content="query")), tools=(tool,)
    )
    payload = build_openai_responses_request(
        request, model="synthetic-review", max_output_tokens=4096
    )
    tools = payload["tools"]
    assert isinstance(tools, list) and isinstance(tools[0], dict)
    parameters = tools[0]["parameters"]
    assert isinstance(parameters, dict) and isinstance(parameters["properties"], dict)
    assert tools[0]["strict"] is True
    required = parameters["required"]
    assert isinstance(required, list)
    assert set(required) == set(parameters["properties"])
    assert parameters["additionalProperties"] is False
    limit = parameters["properties"]["limit"]
    assert isinstance(limit, dict) and "default" not in limit
    assert to_mutable_json_object(tool.input_schema) == original


def test_dynamic_object_schema_is_preserved_with_explicit_non_strict_provider_mode() -> None:
    schema = {
        "type": "object",
        "properties": {"metadata": {"type": "object", "additionalProperties": {"type": "string"}}},
        "required": ["metadata"],
        "additionalProperties": False,
    }
    tool = ToolDefinition(
        name="metadata_tool",
        description="Synthetic dynamic fields",
        input_schema=to_json_object(schema),
        read_only=True,
    )
    request = ModelRequest(
        messages=(SystemMessage(content="safe"), UserMessage(content="query")), tools=(tool,)
    )
    payload = build_openai_responses_request(
        request, model="synthetic-review", max_output_tokens=4096
    )
    tools = payload["tools"]
    assert isinstance(tools, list) and isinstance(tools[0], dict)
    assert tools[0]["strict"] is False and tools[0]["parameters"] == schema
