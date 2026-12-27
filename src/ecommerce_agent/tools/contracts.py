import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    TypeAdapter,
)
from pydantic import JsonValue as PydanticJsonValue

from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.security.actor import ActorContext

type JsonValue = bool | int | float | str | tuple[JsonValue, ...] | Mapping[str, JsonValue] | None
type JsonObject = Mapping[str, JsonValue]

_PYDANTIC_JSON_VALUE_ADAPTER: TypeAdapter[PydanticJsonValue] = TypeAdapter(PydanticJsonValue)
_PYDANTIC_JSON_OBJECT_ADAPTER: TypeAdapter[dict[str, PydanticJsonValue]] = TypeAdapter(
    dict[str, PydanticJsonValue]
)


def _reject_non_finite_numbers(value: PydanticJsonValue) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("JSON numbers must be finite")
    if isinstance(value, list):
        for item in value:
            _reject_non_finite_numbers(item)
    elif isinstance(value, dict):
        for item in value.values():
            _reject_non_finite_numbers(item)


def _thaw_frozen_candidate(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw_frozen_candidate(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_frozen_candidate(item) for item in value]
    return value


def _validate_json_value(value: object) -> PydanticJsonValue:
    if isinstance(value, (MappingProxyType, tuple)):
        value = _thaw_frozen_candidate(value)
    validated = _PYDANTIC_JSON_VALUE_ADAPTER.validate_python(value, strict=True)
    _reject_non_finite_numbers(validated)
    return validated


def _validate_json_object(value: object) -> dict[str, PydanticJsonValue]:
    if isinstance(value, MappingProxyType):
        value = _thaw_frozen_candidate(value)
    validated = _PYDANTIC_JSON_OBJECT_ADAPTER.validate_python(value, strict=True)
    for item in validated.values():
        _reject_non_finite_numbers(item)
    return validated


def _freeze_json_value(value: JsonValue) -> JsonValue:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_json_value(item) for key, item in value.items()})
    if isinstance(value, tuple):
        return tuple(_freeze_json_value(item) for item in value)
    return value


def _freeze_json_object(value: JsonObject) -> JsonObject:
    return MappingProxyType({key: _freeze_json_value(item) for key, item in value.items()})


def to_mutable_json_value(value: JsonValue) -> PydanticJsonValue:
    """Return ordinary JSON containers for serialization or transport."""

    if isinstance(value, Mapping):
        return {key: to_mutable_json_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [to_mutable_json_value(item) for item in value]
    return value


def to_mutable_json_object(value: JsonObject) -> dict[str, PydanticJsonValue]:
    """Return an ordinary JSON object without exposing contract state."""

    return {key: to_mutable_json_value(item) for key, item in value.items()}


type _StrictJsonValue = Annotated[
    JsonValue,
    BeforeValidator(_validate_json_value),
    AfterValidator(_freeze_json_value),
    PlainSerializer(to_mutable_json_value, return_type=PydanticJsonValue),
]
type _StrictJsonObject = Annotated[
    JsonObject,
    BeforeValidator(_validate_json_object),
    AfterValidator(_freeze_json_object),
    PlainSerializer(
        to_mutable_json_object,
        return_type=dict[str, PydanticJsonValue],
    ),
]

_JSON_VALUE_ADAPTER: TypeAdapter[JsonValue] = TypeAdapter(_StrictJsonValue)
_JSON_OBJECT_ADAPTER: TypeAdapter[JsonObject] = TypeAdapter(_StrictJsonObject)


def to_json_value(value: object) -> JsonValue:
    """Validate and deep-freeze a recursive JSON value."""

    return _JSON_VALUE_ADAPTER.validate_python(value)


def to_json_object(value: object) -> JsonObject:
    """Validate and deep-freeze a JSON object."""

    return _JSON_OBJECT_ADAPTER.validate_python(value)


class ToolCallRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str = Field(min_length=1, max_length=128)
    name: str = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    arguments: _StrictJsonObject = Field(
        default_factory=dict,
        validate_default=True,
    )


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Trusted server-owned context that the model cannot populate."""

    actor: ActorContext
    trace_id: UUID | None = None
    run_id: UUID | None = None
    task_mode: TaskMode | None = None
    allowed_tools: frozenset[str] | None = None
    task_modes: tuple[TaskMode, ...] = ()
    mutation_tools: frozenset[str] | None = None
    operation_run_id: UUID | None = None
    catalog_operations: frozenset[str] | None = None


class ToolDefinition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[a-z][a-z0-9_]*$",
    )
    description: str = Field(min_length=1, max_length=1_000)
    input_schema: _StrictJsonObject
    read_only: bool = Field(default=False, strict=True)


class ToolValidationIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: tuple[str | int, ...]
    code: str
    message: str


class ToolError(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    message: str
    retryable: bool = False
    issues: tuple[ToolValidationIssue, ...] = ()


class ToolSuccess(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["success"] = "success"
    tool_call_id: str
    tool_name: str
    output: _StrictJsonValue


class ToolFailure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["error"] = "error"
    tool_call_id: str
    tool_name: str
    error: ToolError


type ToolExecutionResult = ToolSuccess | ToolFailure


class ExecutableTool(Protocol):
    @property
    def definition(self) -> ToolDefinition: ...

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel: ...
