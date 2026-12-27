"""Pure mappings between project model contracts and OpenAI Responses JSON."""

import json
from collections.abc import Mapping
from enum import StrEnum
from typing import NoReturn

from pydantic import JsonValue as PydanticJsonValue
from pydantic import ValidationError

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    AssistantToolCallMessage,
    ModelAnswer,
    ModelContinuation,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.tools.contracts import (
    JsonObject,
    JsonValue,
    ToolCallRequest,
    to_json_object,
    to_json_value,
    to_mutable_json_object,
    to_mutable_json_value,
)

OPENAI_RESPONSES_CONTINUATION_FORMAT = "openai.responses.output.v1"
OPENAI_RESPONSES_OUTPUT_SCHEMA_NAME = "ecommerce_agent_response"


class OpenAIResponsesProtocolErrorCategory(StrEnum):
    INVALID_REQUEST = "invalid_request"
    INVALID_RESPONSE = "invalid_response"
    INVALID_JSON = "invalid_json"


class OpenAIResponsesProtocolError(ValueError):
    """A deliberately payload-free error at the provider protocol boundary."""

    def __init__(
        self,
        category: OpenAIResponsesProtocolErrorCategory = (
            OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST
        ),
        *,
        format_regenerable: bool = False,
        format_regeneration_shopping_only: bool = False,
        output_limit_reached: bool = False,
    ) -> None:
        if type(format_regenerable) is not bool:
            raise TypeError("format_regenerable must be a bool")
        if type(format_regeneration_shopping_only) is not bool:
            raise TypeError("format_regeneration_shopping_only must be a bool")
        if type(output_limit_reached) is not bool:
            raise TypeError("output_limit_reached must be a bool")
        super().__init__("Invalid OpenAI Responses protocol payload.")
        self.category = category
        self.format_regenerable = format_regenerable
        self.format_regeneration_shopping_only = format_regeneration_shopping_only
        self.output_limit_reached = output_limit_reached


class _DuplicateJsonKeyError(ValueError):
    pass


def _reject(
    category: OpenAIResponsesProtocolErrorCategory, *, format_regenerable: bool = False,
) -> NoReturn:
    raise OpenAIResponsesProtocolError(category, format_regenerable=format_regenerable)


def _reject_duplicate_keys(
    pairs: list[tuple[str, PydanticJsonValue]],
) -> dict[str, PydanticJsonValue]:
    result: dict[str, PydanticJsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKeyError
        result[key] = value
    return result


def _reject_non_finite_constant(_: str) -> NoReturn:
    raise ValueError


def _contains_unpaired_surrogate(value: object) -> bool:
    pending: list[object] = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            if any(0xD800 <= ord(character) <= 0xDFFF for character in current):
                return True
        elif isinstance(current, Mapping):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, (list, tuple)):
            pending.extend(current)
    return False


def _decode_strict_json_object(
    value: str,
    category: OpenAIResponsesProtocolErrorCategory,
    *,
    format_regenerable: bool = False,
) -> JsonObject:
    try:
        decoded = json.loads(
            value,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except json.JSONDecodeError:
        _reject(category, format_regenerable=format_regenerable)
    except ValueError:
        _reject(category)
    if not isinstance(decoded, dict):
        _reject(category)
    if _contains_unpaired_surrogate(decoded):
        _reject(category)
    try:
        return to_json_object(decoded)
    except (TypeError, ValueError):
        _reject(category)


def _canonical_json(value: JsonValue) -> str:
    return json.dumps(
        to_mutable_json_value(value),
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _strict_function_schema(
    schema: dict[str, PydanticJsonValue],
) -> dict[str, PydanticJsonValue] | None:
    """Normalize bounded schemas without changing the application's argument contract.

    Dynamic object fields cannot be represented by a closed strict schema. They
    retain their original schema with explicit non-strict generation; execution
    still independently validates and authorizes every argument.
    """
    compatible = True

    def normalize(node: dict[str, PydanticJsonValue]) -> dict[str, PydanticJsonValue]:
        nonlocal compatible
        if {
            "oneOf",
            "allOf",
            "not",
            "if",
            "then",
            "else",
            "dependentRequired",
            "dependentSchemas",
            "patternProperties",
            "prefixItems",
            "propertyNames",
            "unevaluatedProperties",
            "contains",
        }.intersection(node):
            compatible = False
        result = {key: value for key, value in node.items() if key != "default"}
        for keyword in ("properties", "$defs", "definitions"):
            children = node.get(keyword)
            if isinstance(children, dict):
                result[keyword] = {
                    name: normalize(child) if isinstance(child, dict) else child
                    for name, child in children.items()
                }
        for keyword in ("items", "additionalProperties"):
            child = node.get(keyword)
            if isinstance(child, dict):
                result[keyword] = normalize(child)
        alternatives = node.get("anyOf")
        if isinstance(alternatives, list):
            result["anyOf"] = [
                normalize(child) if isinstance(child, dict) else child for child in alternatives
            ]
        kind = node.get("type")
        if (
            kind == "object"
            or (isinstance(kind, list) and "object" in kind)
            or "properties" in node
        ):
            properties = result.get("properties", {})
            if not isinstance(properties, dict) or node.get("additionalProperties") not in (
                None,
                False,
            ):
                compatible = False
            else:
                result["properties"] = properties
                result["required"] = list(properties)
                result["additionalProperties"] = False
        return result

    normalized = normalize(schema)
    return normalized if compatible else None


def _schema_annotations(
    node: PydanticJsonValue, path: str = "",
) -> list[tuple[str, dict[str, PydanticJsonValue]]]:
    if not isinstance(node, dict):
        return []
    annotations = [(path, node)]
    for key, child in node.items():
        if key in {"properties", "$defs", "definitions"} and isinstance(child, dict):
            prefix = path + ("/$defs" if key != "properties" else "")
            for name, field in child.items():
                annotations.extend(_schema_annotations(field, f"{prefix}/{name}"))
        elif key in {"anyOf", "allOf", "oneOf"} and isinstance(child, list):
            for index, alternative in enumerate(child):
                annotations.extend(_schema_annotations(alternative, f"{path}/{key}/{index}"))
        elif key in {"items", "additionalProperties"}:
            annotations.extend(_schema_annotations(child, f"{path}/{key}"))
    return annotations


def _compact_shopping_annotations(payload: dict[str, PydanticJsonValue]) -> None:
    """Move duplicate semantic guidance, leaving schema validation and inputs intact."""
    instructions = payload.get("instructions")
    tools = payload.get("tools")
    if (not isinstance(instructions, str) or "本轮使用内部决策协议2" not in instructions
            or not isinstance(tools, list) or len(tools) < 2):
        return
    roots = [tool.get("parameters") for tool in tools if isinstance(tool, dict)]
    text_options = payload.get("text")
    if isinstance(text_options, dict) and isinstance(format_ := text_options.get("format"), dict):
        roots.append(format_.get("schema"))

    shared: dict[tuple[str, str], list[dict[str, PydanticJsonValue]]] = {}
    for root in roots:
        if not isinstance(root, dict) or not isinstance(properties := root.get("properties"), dict):
            continue
        if not any(
            path.endswith("/decision_version") and node.get("const") == 2
            for path, node in _schema_annotations(properties.get("dialogue"))
        ):
            continue
        for path, node in _schema_annotations(root):
            if (path.startswith(("/dialogue/", "/$defs/")) or path == "/dialogue") and isinstance(
                description := node.get("description"), str
            ):
                shared.setdefault((path, description), []).append(node)
    guide = []
    for (path, description), nodes in shared.items():
        if len(nodes) >= 2:
            guide.append(f"{path}: {description}")
            for node in nodes:
                del node["description"]
    if guide:
        payload["instructions"] = instructions + (
            "\n\nShared shopping schema field descriptions. "
            "Apply each only where the corresponding field exists in the schema.\n"
            + "\n".join(guide)
        )


def _validate_continuation(
    continuation: ModelContinuation | None,
    request: ToolCallRequest,
) -> tuple[dict[str, PydanticJsonValue], ...]:
    if continuation is None or continuation.format != OPENAI_RESPONSES_CONTINUATION_FORMAT:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)

    function_calls: list[ToolCallRequest] = []
    items: list[dict[str, PydanticJsonValue]] = []
    for item in continuation.items:
        item_type = item.get("type")
        if item_type == "reasoning":
            _validate_reasoning_item(
                item,
                OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST,
            )
        elif item_type == "message":
            _, refusals = _read_assistant_content(
                item,
                OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST,
            )
            if refusals:
                _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
        elif item_type == "function_call":
            function_calls.append(
                _parse_function_call(
                    item,
                    OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST,
                )
            )
        else:
            _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
        items.append(to_mutable_json_object(item))

    if len(function_calls) != 1:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
    function_call = function_calls[0]
    if (
        function_call.tool_call_id != request.tool_call_id
        or function_call.name != request.name
        or _canonical_json(function_call.arguments) != _canonical_json(request.arguments)
    ):
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
    return tuple(items)


def _serialize_tool_result(message: ToolResultMessage) -> str:
    try:
        result = to_json_value(message.result.model_dump(mode="json"))
    except (TypeError, ValueError):
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
    return _canonical_json(result)


def _build_openai_responses_request(
    request: ModelRequest,
    model: str,
    max_output_tokens: int,
) -> dict[str, PydanticJsonValue]:
    """Map a valid project transcript to one ordinary Responses request object."""

    if not isinstance(model, str) or not model.strip():
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
    if (
        isinstance(max_output_tokens, bool)
        or not isinstance(max_output_tokens, int)
        or max_output_tokens <= 0
    ):
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
    if request.output_format not in (None, "json_object", "json_schema") or (
        (request.output_format == "json_schema") != (request.output_schema is not None)
    ):
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)

    input_items: list[PydanticJsonValue] = []
    instructions: str | None = None
    active_call: ToolCallRequest | None = None
    seen_tool_turn = False
    user_messages = 0
    last_text_was_user = False

    for index, message in enumerate(request.messages):
        if isinstance(message, SystemMessage):
            if index != 0 or instructions is not None:
                _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
            instructions = message.content
        elif isinstance(message, UserMessage):
            if active_call is not None or seen_tool_turn:
                _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
            user_messages += 1
            last_text_was_user = True
            input_items.append(
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": message.content}],
                }
            )
        elif isinstance(message, AssistantMessage):
            if active_call is not None or seen_tool_turn or not last_text_was_user:
                _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
            input_items.append({"role": "assistant", "content": message.content})
            last_text_was_user = False
        elif isinstance(message, AssistantToolCallMessage):
            if active_call is not None or user_messages == 0 or not last_text_was_user:
                _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
            input_items.extend(_validate_continuation(message.continuation, message.request))
            active_call = message.request
            seen_tool_turn = True
        elif isinstance(message, ToolResultMessage):
            if (
                active_call is None
                or message.result.tool_call_id != active_call.tool_call_id
                or message.result.tool_name != active_call.name
            ):
                _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
            input_items.append(
                {
                    "type": "function_call_output",
                    "call_id": active_call.tool_call_id,
                    "output": _serialize_tool_result(message),
                }
            )
            active_call = None
        else:
            _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)

    if active_call is not None or user_messages == 0 or not last_text_was_user:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)

    tools: list[PydanticJsonValue] = []
    for tool in request.tools:
        original = to_mutable_json_object(tool.input_schema)
        strict = _strict_function_schema(original)
        tools.append(
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": strict if strict is not None else original,
                "strict": strict is not None,
            }
        )
    payload: dict[str, PydanticJsonValue] = {
        "model": model,
        "input": input_items,
        "tools": tools,
        "tool_choice": "auto" if tools else "none",
        "parallel_tool_calls": False,
        "store": False,
        "include": ["reasoning.encrypted_content"],
        "truncation": "disabled",
        "max_output_tokens": max_output_tokens,
    }
    if instructions is not None:
        payload["instructions"] = instructions
    if request.reasoning_effort is not None:
        payload["reasoning"] = {"effort": request.reasoning_effort}
    if request.output_format == "json_schema":
        try:
            schema = to_mutable_json_object(to_json_object(request.output_schema))
        except (TypeError, ValueError):
            _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)
        # Preserve the application's optional fields and null semantics. Output
        # schemas do not use the function-schema strict/required normalization.
        payload["text"] = {"format": {
            "type": "json_schema", "name": OPENAI_RESPONSES_OUTPUT_SCHEMA_NAME, "schema": schema,
        }}
    elif request.output_format is not None:
        payload["text"] = {"format": {"type": request.output_format}}
    return payload


def decode_openai_responses_body(body: bytes) -> JsonObject:
    """Decode a complete Responses body without accepting lossy JSON syntax."""

    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_JSON)
    try:
        return _decode_strict_json_object(
            text,
            OpenAIResponsesProtocolErrorCategory.INVALID_JSON,
        )
    except RecursionError:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_JSON)


def _as_completed_output_items(payload: JsonObject) -> tuple[JsonObject, ...]:
    try:
        strict_payload = to_json_object(payload)
    except (TypeError, ValueError):
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    if strict_payload.get("object") != "response":
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    output = strict_payload.get("output")
    if not isinstance(output, tuple) or not output or len(output) > 128:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    items: list[JsonObject] = []
    for item in output:
        if not isinstance(item, Mapping):
            _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
        try:
            items.append(to_json_object(item))
        except (TypeError, ValueError):
            _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    if strict_payload.get("status") != "completed":
        details = strict_payload.get("incomplete_details")
        if (
            strict_payload.get("status") == "incomplete"
            and isinstance(details, Mapping)
            and details.get("reason") == "max_output_tokens"
            and len(items) == 1
            and items[0].get("type") == "reasoning"
            and items[0].get("status") == "incomplete"
        ):
            _validate_reasoning_item(
                items[0], OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
            )
            # The item remains opaque and is never replayed or treated as text.
            # Runtime may retry this exact shape only for read-only shopping.
            raise OpenAIResponsesProtocolError(
                OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
                format_regenerable=True,
                format_regeneration_shopping_only=True,
                output_limit_reached=True,
            )
        if (strict_payload.get("status") == "incomplete" and isinstance(details, Mapping)
                and details.get("reason") == "max_output_tokens"):
            raise OpenAIResponsesProtocolError(
                OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
                output_limit_reached=True,
            )
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    return tuple(items)


def _require_optional_nonblank_string(
    item: JsonObject,
    field: str,
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    if field in item:
        value = item[field]
        if not isinstance(value, str) or not value.strip():
            _reject(category)


def _require_optional_status(
    item: JsonObject,
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    if "status" in item:
        status = item["status"]
        if not isinstance(status, str) or status not in {
            "in_progress",
            "completed",
            "incomplete",
        }:
            _reject(category)


def _read_assistant_content(
    item: JsonObject,
    category: OpenAIResponsesProtocolErrorCategory,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    item_id = item.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        _reject(category)
    if "phase" in item:
        phase = item["phase"]
        if not isinstance(phase, str) or phase not in {"commentary", "final_answer"}:
            _reject(category)
    if item.get("role") != "assistant" or item.get("status") != "completed":
        _reject(category)
    content = item.get("content")
    if not isinstance(content, tuple) or not content:
        _reject(category)
    output_text: list[str] = []
    refusals: list[str] = []
    for part in content:
        if not isinstance(part, Mapping):
            _reject(category)
        part_type = part.get("type")
        if part_type == "output_text":
            text = part.get("text")
            if not isinstance(text, str):
                _reject(category)
            _validate_output_text_annotations(part, category)
            _validate_output_text_logprobs(part, category)
            output_text.append(text)
        elif part_type == "refusal":
            refusal = part.get("refusal")
            if not isinstance(refusal, str):
                _reject(category)
            refusals.append(refusal)
        else:
            _reject(category)
    return tuple(output_text), tuple(refusals)


def _require_finite_number(
    value: JsonValue,
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value != value
        or value in {float("inf"), float("-inf")}
    ):
        _reject(category)


def _validate_logprob_entry(
    entry: JsonValue,
    category: OpenAIResponsesProtocolErrorCategory,
    *,
    has_top_logprobs: bool,
) -> None:
    if not isinstance(entry, Mapping) or not isinstance(entry.get("token"), str):
        _reject(category)
    bytes_value = entry.get("bytes")
    if not isinstance(bytes_value, tuple):
        _reject(category)
    for byte in bytes_value:
        _require_finite_number(byte, category)
    _require_finite_number(entry.get("logprob"), category)
    if has_top_logprobs:
        top_logprobs = entry.get("top_logprobs")
        if not isinstance(top_logprobs, tuple):
            _reject(category)
        for alternative in top_logprobs:
            _validate_logprob_entry(
                alternative,
                category,
                has_top_logprobs=False,
            )


def _validate_output_text_logprobs(
    part: Mapping[str, JsonValue],
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    if "logprobs" not in part:
        return
    logprobs = part["logprobs"]
    if not isinstance(logprobs, tuple):
        _reject(category)
    for entry in logprobs:
        _validate_logprob_entry(entry, category, has_top_logprobs=True)


def _validate_output_text_annotations(
    part: Mapping[str, JsonValue],
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    if "annotations" not in part:
        _reject(category)
    annotations = part["annotations"]
    if not isinstance(annotations, tuple):
        _reject(category)
    for annotation in annotations:
        if not isinstance(annotation, Mapping):
            _reject(category)
        annotation_type = annotation.get("type")
        if annotation_type == "file_citation":
            required: tuple[str, ...] = ("file_id", "filename", "index")
        elif annotation_type == "url_citation":
            required = ("start_index", "end_index", "title", "url")
        elif annotation_type == "container_file_citation":
            required = (
                "container_id",
                "file_id",
                "filename",
                "start_index",
                "end_index",
            )
        elif annotation_type == "file_path":
            required = ("file_id", "index")
        else:
            _reject(category)
        for field in required:
            value = annotation.get(field)
            if field.endswith("index"):
                if isinstance(value, bool) or not isinstance(value, int):
                    _reject(category)
            elif not isinstance(value, str):
                _reject(category)


def _validate_reasoning_parts(
    value: JsonValue,
    expected_type: str,
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    if not isinstance(value, tuple):
        _reject(category)
    for part in value:
        if not isinstance(part, Mapping):
            _reject(category)
        if part.get("type") != expected_type or not isinstance(part.get("text"), str):
            _reject(category)


def _validate_reasoning_item(
    item: JsonObject,
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    item_id = item.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        _reject(category)
    _require_optional_status(item, category)
    if "summary" not in item:
        _reject(category)
    _validate_reasoning_parts(item["summary"], "summary_text", category)
    if "content" in item:
        _validate_reasoning_parts(item["content"], "reasoning_text", category)
    if "encrypted_content" in item and not isinstance(item["encrypted_content"], str):
        _reject(category)


def _validate_function_call_caller(
    item: JsonObject,
    category: OpenAIResponsesProtocolErrorCategory,
) -> None:
    if "caller" not in item:
        return
    caller = item["caller"]
    if not isinstance(caller, Mapping):
        _reject(category)
    caller_type = caller.get("type")
    if caller_type == "direct":
        if "caller_id" in caller:
            _reject(category)
    elif caller_type == "program":
        caller_id = caller.get("caller_id")
        if not isinstance(caller_id, str) or not caller_id.strip():
            _reject(category)
    else:
        _reject(category)


def _parse_function_call(
    item: JsonObject,
    category: OpenAIResponsesProtocolErrorCategory,
) -> ToolCallRequest:
    _require_optional_nonblank_string(item, "id", category)
    _validate_function_call_caller(item, category)
    _require_optional_nonblank_string(item, "namespace", category)
    if item.get("status") != "completed":
        _reject(category)
    call_id = item.get("call_id")
    name = item.get("name")
    arguments = item.get("arguments")
    if (
        not isinstance(call_id, str)
        or not call_id.strip()
        or not isinstance(name, str)
        or not name.strip()
        or not isinstance(arguments, str)
    ):
        _reject(category)
    parsed_arguments = _decode_strict_json_object(
        arguments,
        category,
        format_regenerable=category == OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
    )
    try:
        return ToolCallRequest(
            tool_call_id=call_id,
            name=name,
            arguments=parsed_arguments,
        )
    except ValidationError:
        _reject(category)


def _single_completed_call_with_reasoning(items: tuple[JsonObject, ...]) -> bool:
    """Recognize a bounded retry envelope without accepting its malformed call."""
    calls = tuple(item for item in items if item.get("type") == "function_call")
    reasoning = tuple(item for item in items if item.get("type") == "reasoning")
    if (
        len(calls) != 1
        or not reasoning
        or len(calls) + len(reasoning) != len(items)
        or calls[0].get("status") != "completed"
        or "content" in calls[0]
        or any("refusal" in item for item in items)
    ):
        return False
    for item in reasoning:
        if item.get("status") != "completed":
            return False
        try:
            _validate_reasoning_item(item, OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
        except OpenAIResponsesProtocolError:
            return False
    return True


def _parse_openai_responses_response(
    payload: JsonObject, *, serialize_parallel_tool_calls: bool = False
) -> ModelResponse:
    """Classify one complete Responses response into the provider-neutral model."""

    items = _as_completed_output_items(payload)
    output_text: list[str] = []
    refusals: list[str] = []
    function_calls: list[ToolCallRequest] = []
    for item in items:
        item_type = item.get("type")
        if item_type == "reasoning":
            _validate_reasoning_item(
                item,
                OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
            )
        elif item_type == "message":
            item_text, item_refusals = _read_assistant_content(
                item,
                OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
            )
            output_text.extend(item_text)
            refusals.extend(item_refusals)
        elif item_type == "function_call":
            try:
                parsed_call = _parse_function_call(
                    item,
                    OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
                )
            except OpenAIResponsesProtocolError as error:
                if not error.format_regenerable and _single_completed_call_with_reasoning(items):
                    # Never construct/replay this call. A read-only shopping run
                    # may regenerate once using its existing budget and usage
                    # guards; reasoning content remains opaque and unused.
                    raise OpenAIResponsesProtocolError(
                        error.category,
                        format_regenerable=True,
                        format_regeneration_shopping_only=True,
                    ) from None
                raise
            function_calls.append(parsed_call)
        else:
            _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)

    if (len(function_calls) > 1 and not serialize_parallel_tool_calls) or (
        refusals and function_calls
    ):
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    if function_calls:
        try:
            continuation_items = items
            if len(function_calls) > 1:
                first_call_index = next(
                    index for index, item in enumerate(items) if item.get("type") == "function_call"
                )
                continuation_items = tuple(
                    item
                    for index, item in enumerate(items)
                    if item.get("type") != "function_call" or index == first_call_index
                )
            continuation = ModelContinuation(
                format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
                items=continuation_items,
            )
            return ModelToolCall(
                request=function_calls[0],
                continuation=continuation,
            )
        except ValidationError:
            _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    if output_text and refusals:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)
    content = "".join(output_text if output_text else refusals)
    if not content.strip():
        # Validation above must finish before empty visible output is eligible.
        # Reasoning remains opaque: it is neither an answer nor replayed here.
        _reject(
            OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE,
            format_regenerable=all(
                item.get("type") == "reasoning" and item.get("status") == "completed"
                for item in items
            ),
        )
    try:
        return ModelAnswer(content=content)
    except ValidationError:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)


def build_openai_responses_request(
    request: ModelRequest,
    model: str,
    max_output_tokens: int,
    *,
    compact_shopping_payload: bool = False,
) -> dict[str, PydanticJsonValue]:
    """Map a valid project transcript to one ordinary Responses request object."""

    try:
        payload = _build_openai_responses_request(request, model, max_output_tokens)
        if compact_shopping_payload:
            _compact_shopping_annotations(payload)
        return payload
    except RecursionError:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_REQUEST)


def parse_openai_responses_response(
    payload: JsonObject, *, serialize_parallel_tool_calls: bool = False
) -> ModelResponse:
    """Classify one complete Responses response into the provider-neutral model."""

    try:
        return _parse_openai_responses_response(
            payload, serialize_parallel_tool_calls=serialize_parallel_tool_calls
        ).model_copy(update={"usage": parse_openai_usage(payload.get("usage"))})
    except RecursionError:
        _reject(OpenAIResponsesProtocolErrorCategory.INVALID_RESPONSE)


def parse_openai_usage(value: object) -> ModelUsage | None:
    """Malformed usage never becomes a coerced or zero token count."""
    if not isinstance(value, Mapping):
        return None
    detail = value.get("input_tokens_details")
    if detail is not None and not isinstance(detail, Mapping):
        return None
    try:
        usage = ModelUsage.model_validate(
            {
                "input_tokens": value.get("input_tokens"),
                "output_tokens": value.get("output_tokens"),
                "cached_input_tokens": detail.get("cached_tokens")
                if isinstance(detail, Mapping)
                else None,
            }
        )
    except ValidationError:
        return None
    if "total_tokens" in value:
        total = value["total_tokens"]
        if type(total) is not int or total != usage.input_tokens + usage.output_tokens:
            return None
    return usage
