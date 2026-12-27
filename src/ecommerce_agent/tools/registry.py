from collections.abc import Iterable, Mapping
from types import MappingProxyType

from ecommerce_agent.tools.contracts import ExecutableTool, ToolDefinition
from ecommerce_agent.tools.errors import DuplicateToolRegistrationError


class ToolRegistry:
    def __init__(self, tools: Iterable[ExecutableTool] = ()) -> None:
        by_name: dict[str, ExecutableTool] = {}
        definitions_by_name: dict[str, ToolDefinition] = {}
        for tool in tools:
            definition = tool.definition
            name = definition.name
            if name in by_name:
                raise DuplicateToolRegistrationError(name)
            by_name[name] = tool
            definitions_by_name[name] = definition
        self._tools: Mapping[str, ExecutableTool] = MappingProxyType(by_name)
        self._definitions = tuple(
            definitions_by_name[name] for name in sorted(definitions_by_name)
        )

    def get(self, name: str) -> ExecutableTool | None:
        return self._tools.get(name)

    def definitions(self) -> tuple[ToolDefinition, ...]:
        return self._definitions
