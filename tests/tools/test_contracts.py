import json
from collections.abc import Mapping, MutableMapping, MutableSequence
from typing import cast

import pytest
from pydantic import ValidationError

from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolDefinition,
    ToolSuccess,
)

BAD_TOOL_CALLS: tuple[dict[str, object], ...] = (
    {"tool_call_id": "", "name": "get_order_status", "arguments": {}},
    {"tool_call_id": "call_1", "name": "GetOrderStatus", "arguments": {}},
    {
        "tool_call_id": "call_1",
        "name": "get_order_status",
        "arguments": {},
        "unexpected": True,
    },
    {
        "tool_call_id": "call_1",
        "name": "get_order_status",
        "arguments": {"not_json": object()},
    },
    {
        "tool_call_id": "call_1",
        "name": "get_order_status",
        "arguments": {"nested": [{"not_json": (1, 2)}]},
    },
)

NON_FINITE_NUMBERS = (
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="positive-infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
)


@pytest.mark.parametrize("payload", BAD_TOOL_CALLS)
def test_tool_call_request_rejects_malformed_or_non_json_input(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ToolCallRequest.model_validate(payload)


def _assert_deeply_immutable(container: Mapping[str, object]) -> None:
    with pytest.raises(TypeError):
        cast(MutableMapping[str, object], container)["added"] = True

    nested = container["nested"]
    assert isinstance(nested, Mapping)
    values = nested["values"]
    assert isinstance(values, tuple)
    with pytest.raises(TypeError):
        cast(MutableSequence[object], values)[0] = "changed"


def test_request_arguments_are_deeply_immutable_and_dump_as_standard_json() -> None:
    request = ToolCallRequest.model_validate(
        {
            "tool_call_id": "call_immutable_request",
            "name": "get_order_status",
            "arguments": {"nested": {"values": [1, 2]}},
        }
    )

    _assert_deeply_immutable(request.arguments)
    assert request.model_dump(mode="json")["arguments"] == {
        "nested": {"values": [1, 2]}
    }
    assert json.loads(request.model_dump_json())["arguments"] == {
        "nested": {"values": [1, 2]}
    }


def test_definition_schema_is_deeply_immutable_and_dumps_as_standard_json() -> None:
    definition = ToolDefinition.model_validate(
        {
            "name": "immutable_tool",
            "description": "A deeply immutable Tool definition.",
            "input_schema": {"nested": {"values": [1, 2]}},
        }
    )

    _assert_deeply_immutable(definition.input_schema)
    assert definition.model_dump(mode="json")["input_schema"] == {
        "nested": {"values": [1, 2]}
    }
    assert json.loads(definition.model_dump_json())["input_schema"] == {
        "nested": {"values": [1, 2]}
    }


def test_success_output_is_deeply_immutable_and_dumps_as_standard_json() -> None:
    success = ToolSuccess.model_validate(
        {
            "tool_call_id": "call_immutable_output",
            "tool_name": "immutable_tool",
            "output": {"nested": {"values": [1, 2]}},
        }
    )

    assert isinstance(success.output, Mapping)
    _assert_deeply_immutable(success.output)
    assert success.model_dump(mode="json")["output"] == {
        "nested": {"values": [1, 2]}
    }
    assert json.loads(success.model_dump_json())["output"] == {
        "nested": {"values": [1, 2]}
    }


@pytest.mark.parametrize("value", NON_FINITE_NUMBERS)
def test_request_arguments_reject_nested_non_finite_numbers(value: float) -> None:
    with pytest.raises(ValidationError):
        ToolCallRequest.model_validate(
            {
                "tool_call_id": "call_non_finite_request",
                "name": "get_order_status",
                "arguments": {"nested": [value]},
            }
        )


@pytest.mark.parametrize("value", NON_FINITE_NUMBERS)
def test_definition_schema_rejects_nested_non_finite_numbers(value: float) -> None:
    with pytest.raises(ValidationError):
        ToolDefinition.model_validate(
            {
                "name": "non_finite_tool",
                "description": "A Tool with an invalid schema.",
                "input_schema": {"nested": [value]},
            }
        )


def test_tool_call_id_accepts_128_characters_and_rejects_129() -> None:
    accepted = ToolCallRequest(
        tool_call_id="c" * 128,
        name="get_order_status",
        arguments={},
    )

    assert len(accepted.tool_call_id) == 128
    with pytest.raises(ValidationError):
        ToolCallRequest(
            tool_call_id="c" * 129,
            name="get_order_status",
            arguments={},
        )


def test_tool_name_accepts_100_characters_and_rejects_101() -> None:
    accepted_name = "a" + ("b" * 99)
    accepted = ToolCallRequest(
        tool_call_id="call_name_boundary",
        name=accepted_name,
        arguments={},
    )

    assert len(accepted.name) == 100
    with pytest.raises(ValidationError):
        ToolCallRequest(
            tool_call_id="call_name_overflow",
            name=accepted_name + "c",
            arguments={},
        )


def test_definition_name_accepts_100_characters_and_rejects_101() -> None:
    accepted_name = "a" + ("b" * 99)
    accepted = ToolDefinition(
        name=accepted_name,
        description="A Tool at the name-length boundary.",
        input_schema={},
    )

    assert len(accepted.name) == 100
    with pytest.raises(ValidationError):
        ToolDefinition(
            name=accepted_name + "c",
            description="A Tool beyond the name-length boundary.",
            input_schema={},
        )
