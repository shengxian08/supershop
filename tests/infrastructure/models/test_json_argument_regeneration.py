import json
from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import SecretStr

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelContinuation,
    ModelRequest,
    UserMessage,
)
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesModelProviderError,
    OpenAIResponsesOptions,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OPENAI_RESPONSES_CONTINUATION_FORMAT,
    OpenAIResponsesProtocolError,
    build_openai_responses_request,
    decode_openai_responses_body,
    parse_openai_responses_response,
)
from ecommerce_agent.tools.contracts import JsonObject, ToolCallRequest, to_json_object


def _response(arguments: str) -> JsonObject:
    return to_json_object(
        {
            "object": "response",
            "status": "completed",
            "usage": {"input_tokens": 13, "output_tokens": 7},
            "output": [
                {
                    "type": "function_call",
                    "id": "fc_001",
                    "call_id": "call_001",
                    "name": "get_order_status",
                    "arguments": arguments,
                    "status": "completed",
                }
            ],
        }
    )


def test_regeneration_marker_defaults_to_false_and_requires_bool() -> None:
    assert ModelProviderError(retryable=True).format_regenerable is False
    assert OpenAIResponsesProtocolError().format_regenerable is False
    with pytest.raises(TypeError):
        ModelProviderError(retryable=False, format_regenerable=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        OpenAIResponsesProtocolError(format_regenerable=1)  # type: ignore[arg-type]


@pytest.mark.parametrize("arguments", ('{"order_no":}', '{"order_no":"10086"', "", '{"x":1,}'))
def test_only_function_argument_json_syntax_is_regenerable(arguments: str) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_response(arguments))
    assert raised.value.category == "invalid_response"
    assert raised.value.format_regenerable is True
    if arguments:
        assert arguments not in str(raised.value)


@pytest.mark.parametrize(
    "arguments",
    (
        '{"x":1,"x":2}',
        '{"x":NaN}',
        '{"x":Infinity}',
        '{"x":1e999}',
        "[]",
        "null",
        '"text"',
        '{"x":"\\ud800"}',
    ),
)
def test_other_argument_validation_failures_are_not_regenerable(arguments: str) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(_response(arguments))
    assert raised.value.format_regenerable is False


@pytest.mark.parametrize("body", (b'{"output":', b'{"x":1,"x":2}', b'{"x":NaN}', b"[]"))
def test_bad_outer_json_is_never_regenerable(body: bytes) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        decode_openai_responses_body(body)
    assert raised.value.format_regenerable is False


def test_invalid_saved_continuation_is_not_a_regenerable_model_response() -> None:
    output = _response('{"order_no":}')["output"]
    assert isinstance(output, tuple)
    item = to_json_object(output[0])
    request = ModelRequest(
        messages=(
            UserMessage(content="查询订单。"),
            AssistantToolCallMessage(
                request=ToolCallRequest(
                    tool_call_id="call_001",
                    name="get_order_status",
                    arguments={"order_no": "10086"},
                ),
                continuation=ModelContinuation(
                    format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
                    items=(item,),
                ),
            ),
        )
    )
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        build_openai_responses_request(request, model="synthetic-test", max_output_tokens=100)
    assert raised.value.category == "invalid_request"
    assert raised.value.format_regenerable is False


class _PayloadStream(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self.body = body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments,regenerable",
    (
        ('{"order_no":}', True),
        ('{"x":1,"x":2}', False),
        ('{"x":NaN}', False),
        ("[]", False),
    ),
)
async def test_provider_preserves_usage_and_marker_without_http_retry(
    arguments: str,
    regenerable: bool,
) -> None:
    calls = 0
    body = json.dumps(
        {
            "object": "response",
            "status": "completed",
            "usage": {"input_tokens": 13, "output_tokens": 7},
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_001",
                    "name": "get_order_status",
                    "arguments": arguments,
                    "status": "completed",
                }
            ],
        }
    ).encode()

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, stream=_PayloadStream(body))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(
            client=client,
            options=OpenAIResponsesOptions(
                api_key=SecretStr("synthetic-key"),
                model="synthetic-test",
                max_output_tokens=100,
                max_response_bytes=4096,
            ),
        )
        with pytest.raises(OpenAIResponsesModelProviderError) as raised:
            await provider.generate(ModelRequest(messages=(UserMessage(content="查询订单。"),)))
    assert calls == 1
    assert raised.value.retryable is False
    assert raised.value.category == "invalid_response"
    assert raised.value.format_regenerable is regenerable
    assert raised.value.usage == ModelUsage(input_tokens=13, output_tokens=7)
    assert arguments not in str(raised.value)
