from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.contracts import ModelRequest, UserMessage
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    build_openai_responses_request,
)


def test_json_mode_is_explicit_and_legacy_requests_stay_unchanged() -> None:
    legacy = ModelRequest(messages=(UserMessage(content="JSON please"),), reasoning_effort="high")
    original = build_openai_responses_request(
        legacy, model="deepseek-flash", max_output_tokens=4096,
    )
    assert "text" not in original and "output_format" not in legacy.model_dump()
    structured = ModelRequest(messages=legacy.messages, reasoning_effort="high",
                              output_format="json_object")
    payload = build_openai_responses_request(
        structured, model="deepseek-flash", max_output_tokens=4096,
    )
    assert payload.pop("text") == {"format": {"type": "json_object"}}
    assert payload == original


@pytest.mark.parametrize("shopping_v2", [False, True])
def test_runtime_context_requests_json_only_for_enabled_shopping(shopping_v2: bool) -> None:
    state = AgentRunState(run_id=uuid4(), user_message="推荐商品", task_mode="shopping",
                          shopping_v2=shopping_v2)
    request = ContextBuilder().build(state, ())
    payload = build_openai_responses_request(
        request, model="deepseek-flash", max_output_tokens=4096,
    )
    assert (payload.get("text") == {"format": {"type": "json_object"}}) is shopping_v2
