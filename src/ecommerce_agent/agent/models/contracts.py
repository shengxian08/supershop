from typing import Annotated, Literal, Protocol, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    SkipValidation,
    model_validator,
)
from pydantic import JsonValue as PydanticJsonValue

from ecommerce_agent.agent.models.preferences import ReasoningEffort
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.tools.contracts import (
    JsonObject,
    ToolCallRequest,
    ToolDefinition,
    ToolExecutionResult,
    to_json_object,
    to_mutable_json_object,
)


def _reject_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


type NonBlankText = Annotated[
    str,
    Field(min_length=1, max_length=100_000),
    AfterValidator(_reject_blank),
]

type StrictJsonObject = Annotated[
    SkipValidation[JsonObject],
    BeforeValidator(to_json_object),
    PlainSerializer(
        to_mutable_json_object,
        return_type=dict[str, PydanticJsonValue],
    ),
]


class ModelContinuation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    format: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9._-]*$",
    )
    items: tuple[StrictJsonObject, ...] = Field(min_length=1, max_length=128)


class SystemMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["system"] = "system"
    content: NonBlankText


class UserMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["user"] = "user"
    content: NonBlankText


class AssistantMessage(BaseModel):
    """A completed, visible answer from a prior conversation turn."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["assistant"] = "assistant"
    content: NonBlankText


type ConversationMessage = UserMessage | AssistantMessage


def validate_completed_history(
    history: tuple[ConversationMessage, ...],
) -> tuple[ConversationMessage, ...]:
    """Accept only bounded, complete user/assistant pairs, never tool protocol."""
    error = "Invalid completed conversation history."
    if not isinstance(history, tuple) or len(history) > 20 or len(history) % 2:
        raise ValueError(error)
    total_bytes = 0
    for index, message in enumerate(history):
        expected_type = UserMessage if index % 2 == 0 else AssistantMessage
        if not isinstance(message, expected_type):
            raise ValueError(error)
        if any(0xD800 <= ord(character) <= 0xDFFF for character in message.content):
            raise ValueError(error)
        size = len(message.content.encode("utf-8"))
        limit = 32_000 if index % 2 == 0 else 32_768
        if size > limit:
            raise ValueError(error)
        total_bytes += size
    if total_bytes > 131_072:
        raise ValueError(error)
    return history


class AssistantToolCallMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["assistant_tool_call"] = "assistant_tool_call"
    request: ToolCallRequest
    continuation: ModelContinuation | None = None


class ToolResultMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["tool_result"] = "tool_result"
    result: ToolExecutionResult


type ModelMessage = Annotated[
    SystemMessage | UserMessage | AssistantMessage | AssistantToolCallMessage | ToolResultMessage,
    Field(discriminator="type"),
]


class ModelRequest(BaseModel):
    references: SessionReferences = EMPTY_REFERENCES
    model_config = ConfigDict(frozen=True, extra="forbid")
    messages: tuple[ModelMessage, ...]
    tools: tuple[ToolDefinition, ...] = ()
    reasoning_effort: ReasoningEffort | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    output_format: Literal["json_object", "json_schema"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    output_schema: StrictJsonObject | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def output_schema_matches_format(self) -> Self:
        if (self.output_format == "json_schema") != (self.output_schema is not None):
            raise ValueError("output_schema is required exactly when output_format is json_schema")
        return self


class ModelAnswer(BaseModel):
    usage: ModelUsage | None = None
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["answer"] = "answer"
    content: NonBlankText


class ModelToolCall(BaseModel):
    usage: ModelUsage | None = None
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["tool_call"] = "tool_call"
    request: ToolCallRequest
    continuation: ModelContinuation | None = None


type ModelResponse = Annotated[
    ModelAnswer | ModelToolCall,
    Field(discriminator="type"),
]


class ModelProvider(Protocol):
    async def generate(self, request: ModelRequest) -> ModelResponse: ...
