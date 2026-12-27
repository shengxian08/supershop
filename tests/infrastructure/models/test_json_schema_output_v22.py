"""Explicit response schemas preserve sparse application contracts and legacy wire shapes."""

import json
from typing import Literal

import httpx
import pytest
from pydantic import JsonValue, SecretStr, ValidationError

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelRequest, UserMessage
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesModelProviderError,
    OpenAIResponsesOptions,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OpenAIResponsesProtocolError,
    build_openai_responses_request,
)
from ecommerce_agent.tools.contracts import to_json_object, to_mutable_json_object
from tests.infrastructure.models.test_json_argument_regeneration import _PayloadStream


def _schema() -> dict[str, JsonValue]:
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "content": {"type": "string"},
            "dialogue": {"$ref": "#/$defs/Decision"},
        },
        "required": ["content"],
        "$defs": {"Decision": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "intent": {"type": "string"},
                "updates": {"type": "object", "additionalProperties": False,
                            "properties": {"max_price_minor": {
                                "anyOf": [{"type": "integer"}, {"type": "null"}],
                                "default": None,
                            }}},
            },
            "required": ["intent"],
        }},
    }


def _structured_request() -> ModelRequest:
    return ModelRequest.model_validate({
        "messages": (UserMessage(content="Return JSON."),), "reasoning_effort": "high",
        "output_format": "json_schema", "output_schema": _schema(),
    })


def test_explicit_schema_maps_exactly_without_strict_or_required_rewriting() -> None:
    request = _structured_request()
    payload = build_openai_responses_request(request, "deepseek-flash", 4096)
    assert payload["text"] == {"format": {
        "type": "json_schema", "name": "ecommerce_agent_response", "schema": _schema(),
    }}
    serialized = json.loads(request.model_dump_json())
    assert serialized["output_schema"] == _schema()
    assert serialized["output_format"] == "json_schema"
    assert ModelRequest.model_validate_json(request.model_dump_json()) == request
    assert payload["reasoning"] == {"effort": "high"} and payload["max_output_tokens"] == 4096


@pytest.mark.parametrize("output_format", [None, "json_object"])
def test_legacy_modes_keep_exact_request_serialization_and_wire_payload(
    output_format: Literal["json_object"] | None,
) -> None:
    request = ModelRequest(messages=(UserMessage(content="Return JSON."),),
                           reasoning_effort="high", output_format=output_format)
    expected_request = {"references": EMPTY_REFERENCES.model_dump(mode="json"),
                        "messages": [{"type": "user", "content": "Return JSON."}],
                        "tools": [], "reasoning_effort": "high"}
    expected_wire: dict[str, object] = {
        "model": "deepseek-flash",
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Return JSON."}]}],
        "tools": [], "tool_choice": "none", "parallel_tool_calls": False,
        "store": False, "include": ["reasoning.encrypted_content"],
        "truncation": "disabled", "max_output_tokens": 4096, "reasoning": {"effort": "high"},
    }
    if output_format is not None:
        expected_request["output_format"] = output_format
        expected_wire["text"] = {"format": {"type": "json_object"}}
    assert request.model_dump_json() == json.dumps(expected_request, separators=(",", ":"))
    assert build_openai_responses_request(request, "deepseek-flash", 4096) == expected_wire


@pytest.mark.parametrize("fields", [
    {"output_format": "json_schema"},
    {"output_format": "json_schema", "output_schema": None},
    {"output_schema": {}},
    {"output_format": None, "output_schema": {}},
    {"output_format": "json_object", "output_schema": {}},
    {"output_format": "unsupported", "output_schema": {}},
])
def test_output_format_and_schema_must_be_a_consistent_pair(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ModelRequest.model_validate({"messages": (UserMessage(content="Return JSON."),), **fields})


@pytest.mark.parametrize("schema", [[], "{}", {"number": float("nan")}, {"value": {1, 2}}])
def test_output_schema_requires_strict_json_object_values(schema: object) -> None:
    with pytest.raises(ValidationError):
        ModelRequest.model_validate({"messages": (UserMessage(content="Return JSON."),),
                                     "output_format": "json_schema", "output_schema": schema})


def test_empty_json_schema_is_present_and_distinct_from_missing_schema() -> None:
    request = ModelRequest.model_validate({"messages": (UserMessage(content="Return JSON."),),
                                           "output_format": "json_schema", "output_schema": {}})
    assert build_openai_responses_request(request, "deepseek-flash", 4096)["text"] == {
        "format": {"type": "json_schema", "name": "ecommerce_agent_response", "schema": {}},
    }


def test_output_schema_is_deeply_frozen_and_wire_schema_is_detached() -> None:
    schema = _schema()
    request = ModelRequest.model_validate({"messages": (UserMessage(content="Return JSON."),),
                                           "output_format": "json_schema", "output_schema": schema})
    properties = schema["properties"]
    assert isinstance(properties, dict)
    properties["injected"] = {"type": "string"}
    assert request.output_schema is not None
    assert to_mutable_json_object(request.output_schema) == _schema()
    with pytest.raises(TypeError):
        request.output_schema["required"] = ["dialogue"]  # type: ignore[index]
    with pytest.raises(TypeError):
        request.output_schema["properties"]["injected"] = {}  # type: ignore[index]
    payload = build_openai_responses_request(request, "deepseek-flash", 4096)
    text = payload["text"]
    assert isinstance(text, dict) and isinstance(text["format"], dict)
    wire_schema = text["format"]["schema"]
    assert isinstance(wire_schema, dict)
    wire_schema["required"] = ["content", "dialogue"]
    assert to_mutable_json_object(request.output_schema) == _schema()


@pytest.mark.parametrize("fields", [
    {"output_format": "json_schema", "output_schema": None},
    {"output_format": "json_object", "output_schema": {}},
    {"output_format": None, "output_schema": {}},
    {"output_format": "json_schema", "output_schema": []},
])
def test_wire_boundary_rejects_bypassed_pair_or_schema_validation(
    fields: dict[str, object],
) -> None:
    request = ModelRequest.model_construct(
        messages=(UserMessage(content="Return JSON."),),
        output_format=fields["output_format"], output_schema=fields["output_schema"],
    )
    with pytest.raises(OpenAIResponsesProtocolError) as raised:
        build_openai_responses_request(request, "deepseek-flash", 4096)
    assert raised.value.category == "invalid_request"


def test_context_can_pass_an_existing_frozen_schema_without_mutating_it() -> None:
    schema = to_json_object(_schema())
    request = ModelRequest(messages=(UserMessage(content="Return JSON."),),
                           output_format="json_schema", output_schema=schema)
    assert request.output_schema == schema
    assert json.loads(request.model_dump_json())["output_schema"] == _schema()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 400])
async def test_provider_sends_schema_once_without_degrading_format_or_changing_gear(
    status: int,
) -> None:
    captured: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        body = {"object": "response", "status": "completed", "output": [{
            "type": "message", "id": "msg", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": '{"content":"Verified."}',
                         "annotations": []}],
        }]} if status == 200 else {"error": {"message": "Unsupported schema"}}
        return httpx.Response(status, stream=_PayloadStream(json.dumps(body).encode()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=OpenAIResponsesOptions(
            api_key=SecretStr("synthetic-key"), endpoint="https://api.deepseek.com/responses",
            model="deepseek-flash", max_output_tokens=4096, max_response_bytes=8192,
        ))
        if status == 200:
            response = await provider.generate(_structured_request())
            assert isinstance(response, ModelAnswer)
        else:
            with pytest.raises(OpenAIResponsesModelProviderError):
                await provider.generate(_structured_request())
    assert len(captured) == 1
    assert captured[0]["text"] == {"format": {
        "type": "json_schema", "name": "ecommerce_agent_response", "schema": _schema(),
    }}
    assert captured[0]["reasoning"] == {"effort": "high"}
    assert captured[0]["max_output_tokens"] == 4096 and captured[0]["model"] == "deepseek-flash"


def test_schema_name_is_stable_and_not_model_or_schema_title_dependent() -> None:
    request = _structured_request()
    schema = to_mutable_json_object(request.output_schema or to_json_object({}))
    schema["title"] = "A Different Local Type"
    updated = request.model_copy(update={"output_schema": to_json_object(schema)})
    first = build_openai_responses_request(request, "model-a", 1)
    second = build_openai_responses_request(updated, "model-b", 2)
    assert isinstance(first["text"], dict) and isinstance(second["text"], dict)
    first_format, second_format = first["text"]["format"], second["text"]["format"]
    assert isinstance(first_format, dict) and isinstance(second_format, dict)
    assert first_format["name"] == second_format["name"] == "ecommerce_agent_response"
