from __future__ import annotations

import asyncio
import io
import json
import logging
import traceback
from collections.abc import AsyncIterator
from typing import SupportsIndex, cast, overload

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from ecommerce_agent.agent.models.contracts import ModelRequest, UserMessage
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesModelProviderError,
    OpenAIResponsesOptions,
)
from ecommerce_agent.observability.logging import JsonFormatter
from ecommerce_agent.tools.contracts import JsonObject, ToolDefinition

_API_KEY = "sk-task-3-secret"
_PROMPT = "prompt-task-3-sentinel"
_BODY_SENTINEL = "body-task-3-sentinel"


class CountingStream(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.iterations = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.iterations += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def _request() -> ModelRequest:
    return ModelRequest(messages=(UserMessage(content=_PROMPT),))


def _options(**overrides: object) -> OpenAIResponsesOptions:
    values: dict[str, object] = {
        "api_key": _API_KEY,
        "model": " gpt-task-3 ",
        "max_output_tokens": 17,
        "max_response_bytes": 1024,
    }
    values.update(overrides)
    return OpenAIResponsesOptions.model_validate(values)


def _answer_body(text: str = "Order is processing.") -> bytes:
    return json.dumps(
        {
            "object": "response",
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "id": "msg_001",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {"type": "output_text", "text": text, "annotations": []}
                    ],
                }
            ],
        }
    ).encode()


@pytest.mark.asyncio
async def test_deepseek_flash_uses_only_the_fixed_deepseek_responses_endpoint() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=CountingStream(_answer_body()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(
            client=client,
            options=_options(
                endpoint="https://api.deepseek.com/responses",
                model="deepseek-flash",
            ),
        )
        await provider.generate(_request())

    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.deepseek.com/responses"
    assert requests[0].headers["authorization"] == f"Bearer {_API_KEY}"
    assert json.loads(requests[0].content)["model"] == "deepseek-flash"


@pytest.mark.asyncio
async def test_deepseek_flash_serializes_parallel_tool_calls() -> None:
    body = json.dumps({
        "object": "response", "status": "completed", "output": [
            {"type": "function_call", "id": "fc_001", "call_id": "call_001",
             "name": "lookup_item", "arguments": '{"item_id":"demo-1"}', "status": "completed"},
            {"type": "function_call", "id": "fc_002", "call_id": "call_002",
             "name": "lookup_item", "arguments": '{"item_id":"demo-2"}', "status": "completed"},
        ],
    }).encode()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=CountingStream(body))
        )
    ) as client:
        provider = OpenAIResponsesModelProvider(
            client=client,
            options=_options(endpoint="https://api.deepseek.com/responses", model="deepseek-flash"),
        )
        result = await provider.generate(_request())

    assert result.type == "tool_call"
    assert result.request.tool_call_id == "call_001"
    assert result.continuation is not None
    assert [
        item["call_id"]
        for item in result.continuation.items
        if item["type"] == "function_call"
    ] == ["call_001"]


async def _provider_for_response(
    response: httpx.Response,
    **option_overrides: object,
) -> OpenAIResponsesModelProvider:
    async def handler(_: httpx.Request) -> httpx.Response:
        return response

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAIResponsesModelProvider(client=client, options=_options(**option_overrides))


def test_options_are_frozen_strict_and_keep_the_secret_masked() -> None:
    options = _options()

    assert options.model == "gpt-task-3"
    assert _options(model=" " + "x" * 256).model == "x" * 256
    assert _API_KEY not in repr(options)
    assert _API_KEY not in options.model_dump_json()
    with pytest.raises(ValidationError) as extra:
        _options(unexpected="extra-task-3-sentinel")
    assert "extra-task-3-sentinel" not in str(extra.value)
    with pytest.raises(ValidationError):
        _options(model=" " )
    with pytest.raises(ValidationError):
        _options(model="x" * 257)
    for field in ("max_output_tokens", "max_response_bytes"):
        with pytest.raises(ValidationError):
            _options(**{field: True})
        with pytest.raises(ValidationError):
            _options(**{field: 0})
    with pytest.raises(ValidationError):
        options.model = "other"


@pytest.mark.parametrize("api_key", ("", " ", SecretStr(""), SecretStr(" ")))
def test_options_reject_blank_plain_and_secret_api_keys_without_leaking_them(
    api_key: str | SecretStr,
) -> None:
    with pytest.raises(ValidationError) as raised:
        _options(api_key=api_key)

    assert "api_key must not be blank" in str(raised.value)
    assert "input_value" not in str(raised.value)
    assert "SecretStr" not in str(raised.value)


@pytest.mark.asyncio
async def test_provider_posts_the_mapped_payload_once_and_borrows_the_client() -> None:
    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, stream=CountingStream(_answer_body()))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    provider = OpenAIResponsesModelProvider(client=client, options=_options())

    result = await provider.generate(_request())

    assert result.type == "answer"
    assert result.content == "Order is processing."
    assert len(calls) == 1
    request = calls[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == f"Bearer {_API_KEY}"
    assert request.headers["accept-encoding"] == "identity"
    assert request.headers["content-type"] == "application/json"
    assert request.headers["accept"] == "application/json"
    payload = json.loads(request.content)
    assert payload["model"] == "gpt-task-3"
    assert payload["input"][0]["content"][0]["text"] == _PROMPT
    assert "stream" not in payload
    assert not client.is_closed
    assert not hasattr(provider, "close")
    assert not hasattr(provider, "aclose")
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_classifies_one_completed_function_call() -> None:
    body = json.dumps(
        {
            "object": "response",
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_001",
                    "name": "get_order_status",
                    "arguments": '{"order_no":"10086"}',
                    "status": "completed",
                }
            ],
        }
    ).encode()
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=CountingStream(body))
        )
    )
    provider = OpenAIResponsesModelProvider(client=client, options=_options())
    request = ModelRequest(
        messages=(UserMessage(content=_PROMPT),),
        tools=(
            ToolDefinition(
                name="get_order_status",
                description="Read an order status.",
                input_schema=cast(
                    JsonObject,
                    {
                        "type": "object",
                        "properties": {"order_no": {"type": "string"}},
                        "required": ["order_no"],
                        "additionalProperties": False,
                    },
                ),
            ),
        ),
    )

    result = await provider.generate(request)

    assert result.type == "tool_call"
    assert result.request.tool_call_id == "call_001"
    assert result.request.arguments == {"order_no": "10086"}
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_does_not_follow_redirects() -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(302, headers={"location": "https://example.test/other"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    provider = OpenAIResponsesModelProvider(client=client, options=_options())

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert calls == 1
    assert raised.value.http_status == 302
    assert not raised.value.retryable
    await client.aclose()


@pytest.mark.asyncio
async def test_exact_body_limit_succeeds_and_response_is_closed() -> None:
    body = _answer_body()
    stream = CountingStream(body)
    response = httpx.Response(200, headers={"content-length": str(len(body))}, stream=stream)
    provider = await _provider_for_response(response, max_response_bytes=len(body))

    result = await provider.generate(_request())

    assert result.type == "answer"
    assert stream.closed
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_advertised_oversized_body_is_rejected_without_stream_iteration() -> None:
    stream = CountingStream(_answer_body())
    provider = await _provider_for_response(
        httpx.Response(200, headers={"content-length": "9"}, stream=stream),
        max_response_bytes=8,
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "body_too_large"
    assert not raised.value.retryable
    assert stream.iterations == 0
    assert stream.closed
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("content_length", ("+1", "-1", " 1", "1 ", "1.0", "9" * 21))
async def test_invalid_content_length_is_non_retryable_and_never_echoed(
    content_length: str,
) -> None:
    stream = CountingStream(_answer_body(_BODY_SENTINEL))
    provider = await _provider_for_response(
        httpx.Response(200, headers={"content-length": content_length}, stream=stream)
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "invalid_content_length"
    assert not raised.value.retryable
    assert content_length not in str(raised.value)
    assert _BODY_SENTINEL not in repr(raised.value)
    assert stream.closed
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_conflicting_content_length_occurrences_are_rejected() -> None:
    stream = CountingStream(_answer_body())
    provider = await _provider_for_response(
        httpx.Response(
            200,
            headers=[("content-length", "10"), ("content-length", "11")],
            stream=stream,
        )
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "invalid_content_length"
    assert stream.iterations == 0
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_body_reader_keeps_only_limit_plus_one_bytes_for_one_byte_chunks() -> None:
    limit = 7
    stream = CountingStream(*(b"x" for _ in range(limit + 20)))
    provider = await _provider_for_response(
        httpx.Response(200, stream=stream), max_response_bytes=limit
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "body_too_large"
    assert stream.iterations == limit + 1
    assert stream.closed
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_giant_transport_chunk_does_not_change_bounded_accumulator_guarantee() -> None:
    provider = await _provider_for_response(
        httpx.Response(200, stream=CountingStream(b"x" * 1_000_000)),
        max_response_bytes=3,
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "body_too_large"
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_non_identity_content_encoding_is_non_retryable_for_success_bodies() -> None:
    stream = CountingStream(_answer_body())
    provider = await _provider_for_response(
        httpx.Response(200, headers={"content-encoding": "gzip"}, stream=stream)
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "unsupported_content_encoding"
    assert not raised.value.retryable
    assert stream.iterations == 0
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "retryable"),
    (
        (408, True),
        (409, True),
        (429, True),
        (500, True),
        (503, True),
        (400, False),
        (401, False),
        (302, False),
    ),
)
async def test_http_statuses_are_classified_without_reading_non_429_bodies(
    status: int, retryable: bool
) -> None:
    stream = CountingStream(_BODY_SENTINEL.encode())
    provider = await _provider_for_response(httpx.Response(status, stream=stream))

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.http_status == status
    assert raised.value.retryable is retryable
    if status != 429:
        assert stream.iterations == 0
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_only_a_bounded_valid_quota_429_is_non_retryable() -> None:
    body = b'{"error":{"code":"insufficient_quota","message":"' + _BODY_SENTINEL.encode() + b'"}}'
    provider = await _provider_for_response(httpx.Response(429, stream=CountingStream(body)))

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "insufficient_quota"
    assert not raised.value.retryable
    assert _BODY_SENTINEL not in str(raised.value)
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_malformed_or_oversized_429_defaults_to_retryable_rate_limit() -> None:
    provider = await _provider_for_response(
        httpx.Response(429, stream=CountingStream(b"{")), max_response_bytes=1
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "rate_limit"
    assert raised.value.retryable
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_protocol_and_transport_errors_are_sanitized_and_retryability_is_preserved() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"network {_BODY_SENTINEL}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAIResponsesModelProvider(client=client, options=_options())

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "transport_error"
    assert raised.value.retryable
    assert _BODY_SENTINEL not in str(raised.value)
    await client.aclose()


@pytest.mark.asyncio
async def test_external_cancellation_propagates_unchanged_and_is_not_mapped() -> None:
    class CancellingStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            raise asyncio.CancelledError
            yield b""  # pragma: no cover

        async def aclose(self) -> None:
            return None

    provider = await _provider_for_response(httpx.Response(200, stream=CancellingStream()))

    with pytest.raises(asyncio.CancelledError):
        await provider.generate(_request())

    await provider._client.aclose()


@pytest.mark.asyncio
async def test_mid_body_transport_error_is_retryable_and_response_is_closed() -> None:
    class FailingStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"{"
            raise httpx.ReadError("private transport body")

        async def aclose(self) -> None:
            self.closed = True

    stream = FailingStream()
    provider = await _provider_for_response(httpx.Response(200, stream=stream))

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "transport_error"
    assert raised.value.retryable
    assert stream.closed
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_provider_request_id_is_validated_and_never_echoes_unsafe_values() -> None:
    request_id = "provider-id-123"
    provider = await _provider_for_response(
        httpx.Response(400, headers={"x-request-id": request_id})
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as valid:
        await provider.generate(_request())

    assert valid.value.provider_request_id == request_id
    await provider._client.aclose()

    unsafe = "evil\n" + _BODY_SENTINEL
    provider = await _provider_for_response(httpx.Response(400, headers={"x-request-id": unsafe}))
    with pytest.raises(OpenAIResponsesModelProviderError) as invalid:
        await provider.generate(_request())
    assert invalid.value.provider_request_id is None
    assert _BODY_SENTINEL not in repr(invalid.value)
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("request_id", ("x" * 513,))
async def test_oversized_provider_request_ids_are_omitted(request_id: str) -> None:
    provider = await _provider_for_response(
        httpx.Response(400, headers={"x-request-id": request_id})
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.provider_request_id is None
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_non_ascii_provider_request_ids_are_omitted() -> None:
    provider = await _provider_for_response(
        httpx.Response(400, headers=[(b"x-request-id", b"unicode-\xff")])
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.provider_request_id is None
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_sanitized_transport_failure_drops_raw_exception_chain_and_secrets() -> None:
    sentinels = (
        _API_KEY,
        _PROMPT,
        "tool-arguments-sentinel",
        "tool-result-sentinel",
        _BODY_SENTINEL,
        "raw-connect-message-sentinel",
    )
    raw_request = httpx.Request(
        "POST",
        "https://provider.example/private",
        headers={"Authorization": f"Bearer {_API_KEY}"},
        content=json.dumps({"prompt": _PROMPT, "items": sentinels}),
    )

    async def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("raw-connect-message-sentinel", request=raw_request)

    stream = io.StringIO()
    logger = logging.getLogger("ecommerce_agent.infrastructure.models.openai_responses")
    handler_for_log = logging.StreamHandler(stream)
    handler_for_log.setFormatter(JsonFormatter())
    logger.addHandler(handler_for_log)
    try:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OpenAIResponsesModelProvider(client=client, options=_options())
        with pytest.raises(OpenAIResponsesModelProviderError) as raised:
            await provider.generate(_request())
        await client.aclose()
    finally:
        logger.removeHandler(handler_for_log)
        handler_for_log.close()

    error = raised.value
    rendered = "".join(traceback.format_exception(error))
    assert error.__cause__ is None
    assert error.__context__ is None
    for sentinel in sentinels:
        assert sentinel not in str(error)
        assert sentinel not in repr(error)
        assert sentinel not in rendered
        assert sentinel not in stream.getvalue()


@pytest.mark.asyncio
async def test_cancellation_during_stream_opening_propagates_and_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAIResponsesModelProvider(client=client, options=_options())

    with pytest.raises(asyncio.CancelledError):
        await provider.generate(_request())

    assert not [record for record in caplog.records if record.msg == "model_provider_failed"]
    await client.aclose()


@pytest.mark.asyncio
async def test_body_cancellation_closes_stream_and_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class ClosingCancellingStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            raise asyncio.CancelledError
            yield b""  # pragma: no cover

        async def aclose(self) -> None:
            self.closed = True

    stream = ClosingCancellingStream()
    provider = await _provider_for_response(httpx.Response(200, stream=stream))

    with pytest.raises(asyncio.CancelledError):
        await provider.generate(_request())

    assert stream.closed
    assert not [record for record in caplog.records if record.msg == "model_provider_failed"]
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    (
        [],
        [("x-request-id", "same-id"), ("x-request-id", "same-id")],
        [("x-request-id", "first"), ("x-request-id", "second")],
    ),
)
async def test_missing_or_duplicate_provider_request_ids_are_omitted(
    headers: list[tuple[str, str]],
) -> None:
    provider = await _provider_for_response(httpx.Response(400, headers=headers))

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.provider_request_id is None
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_identical_duplicate_content_lengths_are_accepted() -> None:
    body = _answer_body()
    provider = await _provider_for_response(
        httpx.Response(
            200,
            headers=[("content-length", str(len(body))), ("content-length", str(len(body)))],
            stream=CountingStream(body),
        )
    )

    assert (await provider.generate(_request())).type == "answer"
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_lying_smaller_content_length_is_rejected_by_the_streamed_sentinel() -> None:
    provider = await _provider_for_response(
        httpx.Response(200, headers={"content-length": "1"}, stream=CountingStream(b"x" * 9)),
        max_response_bytes=8,
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "body_too_large"
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_giant_chunk_is_sliced_to_the_owned_sentinel_before_accumulation() -> None:
    class SliceObservedBytes(bytes):
        slices: list[slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]]

        def __new__(cls) -> SliceObservedBytes:
            return super().__new__(cls, b"x" * 100_000)

        def __init__(self) -> None:
            self.slices = []

        @overload
        def __getitem__(self, key: SupportsIndex, /) -> int: ...

        @overload
        def __getitem__(
            self,
            key: slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None],
            /,
        ) -> bytes: ...

        def __getitem__(
            self,
            key: SupportsIndex
            | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None],
            /,
        ) -> int | bytes:
            if isinstance(key, slice):
                self.slices.append(key)
            return super().__getitem__(key)

    chunk = SliceObservedBytes()
    provider = await _provider_for_response(
        httpx.Response(200, stream=CountingStream(chunk)), max_response_bytes=3
    )

    with pytest.raises(OpenAIResponsesModelProviderError):
        await provider.generate(_request())

    assert chunk.slices == [slice(None, 4, None)]
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_exact_error_type_quota_is_non_retryable() -> None:
    provider = await _provider_for_response(
        httpx.Response(429, stream=CountingStream(b'{"error":{"type":"insufficient_quota"}}'))
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "insufficient_quota"
    assert not raised.value.retryable
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ("Insufficient_quota", "insufficient_quota ", "quota"))
async def test_near_match_quota_values_remain_retryable(value: str) -> None:
    provider = await _provider_for_response(
        httpx.Response(429, stream=CountingStream(json.dumps({"error": {"code": value}}).encode()))
    )

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "rate_limit"
    assert raised.value.retryable
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    (
        httpx.Response(429, stream=CountingStream(b"{")),
        httpx.Response(429, headers={"content-encoding": "gzip"}, stream=CountingStream(b"{}")),
        httpx.Response(429, headers={"content-length": "9"}, stream=CountingStream(b"{}")),
    ),
)
async def test_malformed_unsupported_or_oversized_429_bodies_fall_back_to_rate_limit(
    response: httpx.Response,
) -> None:
    provider = await _provider_for_response(response, max_response_bytes=8)

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "rate_limit"
    assert raised.value.retryable
    await provider._client.aclose()


@pytest.mark.asyncio
async def test_builtin_timeout_error_is_not_mapped_or_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        raise TimeoutError("builtin-timeout-sentinel")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAIResponsesModelProvider(client=client, options=_options())

    with pytest.raises(TimeoutError, match="builtin-timeout-sentinel"):
        await provider.generate(_request())

    assert not [record for record in caplog.records if record.msg == "model_provider_failed"]
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "category"),
    (
        (b"{", "invalid_json"),
        (b'{"object":"response","status":"queued","output":[]}', "invalid_response"),
    ),
)
async def test_task2_protocol_errors_map_to_their_exact_sanitized_categories(
    body: bytes,
    category: str,
) -> None:
    provider = await _provider_for_response(httpx.Response(200, stream=CountingStream(body)))

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == category
    assert not raised.value.retryable
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("item_type", "field", "value"),
    (
        ("reasoning", "status", {}),
        ("reasoning", "status", [{}]),
        ("message", "phase", {}),
        ("message", "phase", [{}]),
    ),
)
async def test_provider_sanitizes_non_string_optional_status_or_phase_and_logs_category(
    caplog: pytest.LogCaptureFixture,
    item_type: str,
    field: str,
    value: object,
) -> None:
    if item_type == "reasoning":
        item = {"type": "reasoning", "id": "rs_test", "summary": [], field: value}
    else:
        item = {
            "type": "message",
            "id": "msg_test",
            "role": "assistant",
            "status": "completed",
            field: value,
            "content": [{"type": "output_text", "text": "answer", "annotations": []}],
        }
    body = json.dumps({"object": "response", "status": "completed", "output": [item]}).encode()
    provider = await _provider_for_response(httpx.Response(200, stream=CountingStream(body)))

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "invalid_response"
    assert not raised.value.retryable
    records = [record for record in caplog.records if record.msg == "model_provider_failed"]
    assert [
        cast(str, record.__dict__["provider_error_category"]) for record in records
    ] == ["invalid_response"]
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    (httpx.ReadTimeout("timeout"), httpx.RemoteProtocolError("protocol")),
)
async def test_httpx_timeout_and_protocol_errors_are_retryable(error: httpx.TransportError) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        raise error

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAIResponsesModelProvider(client=client, options=_options())

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == "transport_error"
    assert raised.value.retryable
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected_category"),
    (
        (httpx.Response(400, stream=CountingStream(b"status")), "http_error"),
        (
            httpx.Response(
                429,
                stream=CountingStream(b'{"error":{"code":"insufficient_quota"}}'),
            ),
            "insufficient_quota",
        ),
        (httpx.Response(429, stream=CountingStream(b"{")), "rate_limit"),
        (
            httpx.Response(
                200,
                headers=[("content-length", "1"), ("content-length", "2")],
                stream=CountingStream(b"content-length"),
            ),
            "invalid_content_length",
        ),
        (
            httpx.Response(
                200,
                headers={"content-encoding": "gzip"},
                stream=CountingStream(b"encoding"),
            ),
            "unsupported_content_encoding",
        ),
    ),
)
async def test_stream_closes_for_status_and_body_failure_families(
    response: httpx.Response,
    expected_category: str,
) -> None:
    stream = response.stream
    assert isinstance(stream, CountingStream)
    provider = await _provider_for_response(response)

    with pytest.raises(OpenAIResponsesModelProviderError) as raised:
        await provider.generate(_request())

    assert raised.value.category == expected_category
    assert stream.closed
    await provider._client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    (
        httpx.Response(200, stream=CountingStream(b"{malformed-body-sentinel")),
        httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            stream=CountingStream(b"unsupported-body-sentinel"),
        ),
    ),
)
async def test_malformed_or_unsupported_body_sentinels_never_escape_failure_surfaces(
    response: httpx.Response,
) -> None:
    stream = io.StringIO()
    logger = logging.getLogger("ecommerce_agent.infrastructure.models.openai_responses")
    handler_for_log = logging.StreamHandler(stream)
    handler_for_log.setFormatter(JsonFormatter())
    logger.addHandler(handler_for_log)
    try:
        provider = await _provider_for_response(response)
        with pytest.raises(OpenAIResponsesModelProviderError) as raised:
            await provider.generate(_request())
        await provider._client.aclose()
    finally:
        logger.removeHandler(handler_for_log)
        handler_for_log.close()

    error = raised.value
    rendered = "".join(traceback.format_exception(error))
    for sentinel in ("malformed-body-sentinel", "unsupported-body-sentinel"):
        assert sentinel not in str(error)
        assert sentinel not in repr(error)
        assert sentinel not in rendered
        assert sentinel not in stream.getvalue()
    assert error.__cause__ is None
    assert error.__context__ is None
