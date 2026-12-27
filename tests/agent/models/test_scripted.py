from typing import cast

import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelToolCall,
    SystemMessage,
)
from ecommerce_agent.agent.models.errors import ScriptedModelExhaustedError
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.tools.contracts import ToolCallRequest


def request(content: str) -> ModelRequest:
    return ModelRequest(messages=(SystemMessage(content=content),))


@pytest.mark.asyncio
async def test_scripted_provider_returns_responses_and_records_requests() -> None:
    call = ModelToolCall(
        request=ToolCallRequest(
            tool_call_id="call_001",
            name="get_order_status",
            arguments={"order_no": "10086"},
        )
    )
    answer = ModelAnswer(content="The order is processing.")
    provider = ScriptedModelProvider((call, answer))

    first_request = request("first")
    second_request = request("second")
    assert await provider.generate(first_request) == call
    assert await provider.generate(second_request) == answer
    assert provider.requests == (first_request, second_request)
    assert provider.remaining == 0
    with pytest.raises(AttributeError):
        cast(list[ModelRequest], provider.requests).append(first_request)


@pytest.mark.asyncio
async def test_scripted_provider_exhaustion_is_safe_and_non_retryable() -> None:
    provider = ScriptedModelProvider(())

    with pytest.raises(ScriptedModelExhaustedError) as captured:
        await provider.generate(request("request"))

    assert captured.value.retryable is False
    assert str(captured.value) == "Model provider script exhausted"
    assert provider.requests == (request("request"),)
