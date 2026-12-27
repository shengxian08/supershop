from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict

from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolContext,
    ToolDefinition,
    to_json_object,
)


class StubOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str


class StubTool:
    def __init__(self, name: str) -> None:
        self._name = name
        self.calls: list[tuple[ToolContext, dict[str, JsonValue]]] = []

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self._name,
            description=f"Stub tool {self._name}",
            input_schema=to_json_object(
                {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                }
            ),
        )

    async def invoke(
        self,
        *,
        context: ToolContext,
        arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        return StubOutput(value=self._name)
