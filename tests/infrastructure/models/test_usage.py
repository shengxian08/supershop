import json

import httpx
import pytest

from ecommerce_agent.agent.models.contracts import ModelRequest, UserMessage
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesModelProviderError,
)
from tests.infrastructure.models.test_openai_responses import CountingStream, _options


@pytest.mark.asyncio
async def test_invalid_completed_body_keeps_reported_usage_without_payload() -> None:
    async def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=CountingStream(
                json.dumps(
                    {
                        "object": "response",
                        "status": "incomplete",
                        "output": [],
                        "usage": {"input_tokens": 11, "output_tokens": 3},
                    }
                ).encode()
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=_options())
        with pytest.raises(OpenAIResponsesModelProviderError) as caught:
            await provider.generate(ModelRequest(messages=(UserMessage(content="private prompt"),)))
        assert caught.value.usage is not None
        assert caught.value.usage.input_tokens == 11
        assert "private prompt" not in str(caught.value)


@pytest.mark.asyncio
async def test_bounded_input_rejected_before_http() -> None:
    calls: list[httpx.Request] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=_options(max_input_bytes=10))
        with pytest.raises(OpenAIResponsesModelProviderError):
            await provider.generate(ModelRequest(messages=(UserMessage(content="long input"),)))
        assert calls == []
