import json
from typing import Literal

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from ecommerce_agent.agent.models.contracts import ModelRequest, UserMessage
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)


def test_unset_effort_preserves_legacy_serialized_request_budget() -> None:
    request = ModelRequest(messages=(UserMessage(content="Read only."),))
    assert "reasoning_effort" not in request.model_dump(mode="json")


@pytest.mark.asyncio
@pytest.mark.parametrize("effort,deepseek", [
    ("low", "none"), ("medium", "low"), ("high", "high"), ("xhigh", "max"),
])
@pytest.mark.parametrize("endpoint", [
    "https://api.openai.com/v1/responses", "https://api.deepseek.com/responses",
])
async def test_reasoning_gear_reaches_the_provider_with_endpoint_mapping(
    effort: str,
    deepseek: str,
    endpoint: Literal["https://api.openai.com/v1/responses", "https://api.deepseek.com/responses"],
) -> None:
    captured: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps({
            "object": "response", "status": "completed", "output": [{
                "type": "message", "id": "msg_effort", "role": "assistant",
                "status": "completed", "content": [{
                    "type": "output_text", "text": "Verified.", "annotations": [],
                }],
            }],
        }).encode()))

    request = ModelRequest.model_validate({
        "messages": (UserMessage(content="Read the selected item."),),
        "reasoning_effort": effort,
    })
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=OpenAIResponsesOptions(
            api_key=SecretStr("unit-only-key"), endpoint=endpoint, model="unit-model",
            max_output_tokens=512, max_response_bytes=4096,
        ))
        await provider.generate(request)
    expected = deepseek if endpoint == "https://api.deepseek.com/responses" else effort
    assert len(captured) == 1
    assert captured[0]["reasoning"] == {"effort": expected}
    assert captured[0]["store"] is False


@pytest.mark.parametrize("effort", ["max", "ultra", "", False, 4, {"effort": "high"}])
def test_reasoning_gear_rejects_invalid_public_levels(effort: object) -> None:
    with pytest.raises(ValidationError):
        ModelRequest.model_validate({
            "messages": (UserMessage(content="Read only."),), "reasoning_effort": effort,
        })
