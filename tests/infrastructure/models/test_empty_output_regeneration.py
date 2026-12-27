"""The provider's completed reasoning-only shape is never a visible answer."""

import json
from typing import cast

import httpx
import pytest
from pydantic import SecretStr

from ecommerce_agent.agent.models.contracts import ModelRequest, UserMessage
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesModelProviderError,
    OpenAIResponsesOptions,
    _ProviderFailure,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OpenAIResponsesProtocolError,
    parse_openai_responses_response,
)
from ecommerce_agent.tools.contracts import JsonObject, to_json_object, to_mutable_json_object
from tests.infrastructure.models.test_json_argument_regeneration import _PayloadStream
from tests.infrastructure.models.test_openai_responses_protocol import (
    _assistant_message,
    _completed_response,
)

HIDDEN_TEXT = "private reasoning must never become an answer"
USAGE = ModelUsage(input_tokens=13, output_tokens=7)


def reasoning_only() -> JsonObject:
    return to_json_object(
        {
            **_completed_response(
                cast(
                    JsonObject,
                    {
                        "type": "reasoning",
                        "id": "rs_empty",
                        "status": "completed",
                        "summary": [],
                        "content": [{"type": "reasoning_text", "text": HIDDEN_TEXT}],
                    },
                )
            ),
            "usage": {"input_tokens": 13, "output_tokens": 7},
        }
    )


def test_completed_valid_reasoning_only_is_regenerable_and_payload_free() -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(reasoning_only())
    assert raised.value.category == "invalid_response"
    assert raised.value.format_regenerable is True
    assert HIDDEN_TEXT not in str(raised.value)


@pytest.mark.parametrize(
    "invalid",
    (
        "missing_summary",
        "missing_id",
        "missing_item_status",
        "incomplete_item",
        "incomplete_response",
        "invalid_content",
        "empty_output",
        "blank_message",
        "unknown_item",
    ),
)
def test_other_empty_or_malformed_responses_do_not_gain_regeneration(invalid: str) -> None:
    payload = to_mutable_json_object(reasoning_only())
    output = payload["output"]
    assert isinstance(output, list) and isinstance(output[0], dict)
    item = output[0]
    if invalid == "missing_summary":
        item.pop("summary")
    elif invalid == "missing_id":
        item.pop("id")
    elif invalid == "missing_item_status":
        item.pop("status")
    elif invalid == "incomplete_item":
        item["status"] = "incomplete"
    elif invalid == "incomplete_response":
        payload["status"] = "incomplete"
    elif invalid == "invalid_content":
        item["content"] = [{"type": "reasoning_text", "text": 42}]
    elif invalid == "empty_output":
        payload["output"] = []
    elif invalid == "blank_message":
        output.append(
            to_mutable_json_object(
                _assistant_message(to_json_object({"type": "output_text", "text": " "}))
            )
        )
    else:
        output.append({"type": "unknown"})
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(to_json_object(payload))
    assert raised.value.format_regenerable is False


@pytest.mark.asyncio
async def test_actual_provider_preserves_empty_response_usage_without_http_retry() -> None:
    calls = 0

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.dumps(to_mutable_json_object(reasoning_only())).encode()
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
            await provider.generate(ModelRequest(messages=(UserMessage(content="Why?"),)))
    assert calls == 1
    assert raised.value.format_regenerable is True
    assert raised.value.retryable is False
    assert raised.value.usage == USAGE
    assert HIDDEN_TEXT not in str(raised.value)


def truncated_reasoning_only() -> JsonObject:
    payload = to_mutable_json_object(reasoning_only())
    payload["status"] = "incomplete"
    payload["incomplete_details"] = {"reason": "max_output_tokens"}
    output = payload["output"]
    assert isinstance(output, list) and isinstance(output[0], dict)
    output[0]["status"] = "incomplete"
    return to_json_object(payload)


def test_output_limit_reasoning_only_has_shopping_scoped_recovery_marker() -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(truncated_reasoning_only())
    assert raised.value.format_regenerable is True
    assert raised.value.format_regeneration_shopping_only is True
    assert HIDDEN_TEXT not in str(raised.value)


@pytest.mark.parametrize("shape", [
    "different_reason", "missing_reason", "message", "function_call", "completed_reasoning",
    "missing_summary", "invalid_content", "two_reasoning_items",
])
def test_only_exact_output_limit_reasoning_shape_can_recover(shape: str) -> None:
    payload = to_mutable_json_object(truncated_reasoning_only())
    output = payload["output"]
    assert isinstance(output, list) and isinstance(output[0], dict)
    if shape == "different_reason":
        payload["incomplete_details"] = {"reason": "content_filter"}
    elif shape == "missing_reason":
        payload.pop("incomplete_details")
    elif shape in {"message", "function_call"}:
        output.append({"type": shape})
    elif shape == "completed_reasoning":
        output[0]["status"] = "completed"
    elif shape == "missing_summary":
        output[0].pop("summary")
    elif shape == "invalid_content":
        output[0]["content"] = [{"type": "reasoning_text", "text": 42}]
    else:
        output.append(dict(output[0]))
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(to_json_object(payload))
    assert raised.value.format_regenerable is False


@pytest.mark.asyncio
async def test_incomplete_marker_and_usage_survive_provider_failure_roundtrip() -> None:
    calls = 0

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, stream=_PayloadStream(
            json.dumps(to_mutable_json_object(truncated_reasoning_only())).encode(),
        ))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=OpenAIResponsesOptions(
            api_key=SecretStr("synthetic-key"), model="synthetic-test", max_output_tokens=100,
            max_response_bytes=4096,
        ))
        with pytest.raises(OpenAIResponsesModelProviderError) as raised:
            await provider.generate(ModelRequest(messages=(UserMessage(content="Why?"),)))
    restored = _ProviderFailure.from_provider_error(raised.value).to_error()
    assert calls == 1 and restored.usage == USAGE and restored.retryable is False
    assert restored.format_regenerable and restored.format_regeneration_shopping_only
    assert HIDDEN_TEXT not in str(restored)
