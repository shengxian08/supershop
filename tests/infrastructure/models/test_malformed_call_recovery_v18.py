"""A bounded malformed tool envelope can be regenerated, never executed or replayed."""

import json
from dataclasses import replace

import httpx
import pytest
from pydantic import JsonValue, SecretStr

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OpenAIResponsesProtocolError,
    parse_openai_responses_response,
)
from ecommerce_agent.tools.contracts import to_json_object
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, options, runtime
from tests.agent.runtime.test_runtime_identity_v11 import detail_output
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS
from tests.infrastructure.models.test_json_argument_regeneration import _PayloadStream

HIDDEN = "opaque private reasoning not used for decisions"


def _payload() -> dict[str, JsonValue]:
    return {
        "object": "response", "status": "completed",
        "usage": {"input_tokens": 13, "output_tokens": 7},
        "output": [
            {"type": "reasoning", "id": "rs_broken", "status": "completed", "summary": [],
             "content": [{"type": "reasoning_text", "text": HIDDEN}]},
            {"type": "function_call", "id": "fc_broken", "call_id": "broken_call",
             "status": "completed", "name": "get_product_detail", "arguments": {}},
        ],
    }


def _items(payload: dict[str, JsonValue]) -> list[JsonValue]:
    output = payload["output"]
    assert isinstance(output, list)
    return output


@pytest.mark.parametrize("field,value", [
    ("arguments", {}), ("arguments", None), ("arguments", "[]"),
    ("arguments", '{"x":1,"x":2}'), ("arguments", '{"x":NaN}'),
    ("call_id", ""), ("call_id", "x" * 129), ("call_id", 17),
    ("name", ""), ("name", "bad.tool.name"), ("id", ""),
    ("caller", {"type": "unknown"}), ("namespace", False),
])
@pytest.mark.parametrize("reverse_order", [False, True])
def test_completed_reasoning_and_single_bad_call_get_only_shopping_recovery(
    field: str, value: JsonValue, reverse_order: bool,
) -> None:
    payload = _payload()
    output = _items(payload)
    call = output[1]
    assert isinstance(call, dict)
    call["arguments"] = "{}"
    call[field] = value
    if reverse_order:
        output.reverse()
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(to_json_object(payload))
    assert raised.value.category == "invalid_response"
    assert raised.value.format_regenerable and raised.value.format_regeneration_shopping_only
    assert HIDDEN not in str(raised.value) and "broken_call" not in str(raised.value)


@pytest.mark.parametrize("shape", [
    "no_reasoning", "second_call", "visible_message", "refusal_message", "unknown_item",
    "incomplete_container", "incomplete_call", "missing_call_status", "bad_reasoning_id",
    "bad_reasoning_summary", "bad_reasoning_content", "missing_reasoning_status",
    "incomplete_reasoning", "bad_reasoning_after_call",
    "embedded_call_content", "embedded_call_refusal", "embedded_reasoning_refusal",
])
def test_other_shapes_do_not_gain_malformed_call_recovery(shape: str) -> None:
    payload = _payload()
    output = _items(payload)
    reasoning, call = output
    assert isinstance(reasoning, dict) and isinstance(call, dict)
    if shape == "no_reasoning":
        output.pop(0)
    elif shape == "second_call":
        output.append(dict(call))
    elif shape in {"visible_message", "refusal_message"}:
        output.append({"type": "message", "id": "msg", "role": "assistant",
                       "status": "completed", "content": [
                           {"type": "output_text", "text": "Visible", "annotations": []}
                           if shape == "visible_message" else
                           {"type": "refusal", "refusal": "Declined"},
                       ]})
    elif shape == "unknown_item":
        output.append({"type": "unknown"})
    elif shape == "incomplete_container":
        payload["status"] = "incomplete"
    elif shape == "incomplete_call":
        call["status"] = "incomplete"
    elif shape == "missing_call_status":
        call.pop("status")
    elif shape == "bad_reasoning_id":
        reasoning.pop("id")
    elif shape == "bad_reasoning_summary":
        reasoning["summary"] = "bad"
    elif shape == "bad_reasoning_content":
        reasoning["content"] = [{"type": "reasoning_text", "text": 42}]
    elif shape == "missing_reasoning_status":
        reasoning.pop("status")
    elif shape == "incomplete_reasoning":
        reasoning["status"] = "incomplete"
    elif shape == "embedded_call_content":
        call["content"] = [{"type": "output_text", "text": "Visible"}]
    elif shape == "embedded_call_refusal":
        call["refusal"] = "Declined"
    elif shape == "embedded_reasoning_refusal":
        reasoning["refusal"] = "Declined"
    else:
        reasoning["summary"] = "bad"
        output.reverse()
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        parse_openai_responses_response(to_json_object(payload))
    assert not raised.value.format_regenerable
    assert not raised.value.format_regeneration_shopping_only


def _valid_tool_response() -> dict[str, JsonValue]:
    payload = _payload()
    output = _items(payload)
    call = output[1]
    assert isinstance(call, dict)
    call["call_id"] = "valid_call"
    call["arguments"] = json.dumps({
        "product_id": str(IDS[0]),
        "dialogue": {"intent": "product_detail", "updates": {}, "evidence": {}},
    })
    return payload


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    "valid_retry", "second_malformed", "unknown_usage", "legacy", "write", "metadata_spent",
])
async def test_real_provider_boundary_preserves_retry_scope_usage_and_no_invalid_history(
    scenario: str,
) -> None:
    first = _payload()
    if scenario == "unknown_usage":
        first.pop("usage")
    if scenario == "metadata_spent":
        first["output"] = [{"type": "message", "id": "no_semantics", "role": "assistant",
                            "status": "completed", "content": [
            {"type": "output_text", "text": '{"outcome":"unknown","content":"Unknown"}',
             "annotations": []},
        ]}]
    payloads = [first, _payload() if scenario in {"second_malformed", "metadata_spent"}
                else _valid_tool_response()]
    requests: list[dict[str, JsonValue]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, stream=_PayloadStream(
            json.dumps(payloads[len(requests) - 1]).encode(),
        ))

    detail = StubTool("get_product_detail", output=detail_output(IDS[0]))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=OpenAIResponsesOptions(
            api_key=SecretStr("synthetic-key"), model="synthetic-test", max_output_tokens=100,
            max_response_bytes=8192,
        ))
        result = await runtime(provider, detail, runtime_options=replace(
            options(), shopping_dialogue_v2_enabled=scenario != "legacy",
        )).run(run_id=RUN_ID, user_message=(
            "把第一款加入购物车" if scenario == "write" else "查看第一款详情"
        ), task_mode="shopping", tool_context=TOOL_CONTEXT, reasoning_effort="high",
            references=SessionReferences(candidate_product_ids=IDS[:1]))
    expected_calls = 2 if scenario in {"valid_retry", "second_malformed", "metadata_spent"} else 1
    assert len(requests) == result.model_steps == expected_calls
    assert result.usage is not None
    assert result.usage.model_calls == expected_calls
    assert result.usage.reported_calls == (0 if scenario == "unknown_usage" else expected_calls)
    assert all(r["max_output_tokens"] == 100 and r["reasoning"] == {"effort": "high"}
               for r in requests)
    assert all(HIDDEN not in json.dumps(r) and "broken_call" not in json.dumps(r)
               for r in requests)
    if scenario == "valid_retry":
        assert isinstance(result, AgentRunSuccess)
        assert len(detail.calls) == result.tool_calls == 1
        assert detail.calls[0][1]["product_id"] == str(IDS[0])
        assert result.usage.input_tokens == 26 and result.usage.output_tokens == 14
    else:
        assert isinstance(result, AgentRunFailure)
        assert result.error.code == "MODEL_PROVIDER_FAILED"
        assert not detail.calls and result.tool_calls == 0
