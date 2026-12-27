import pytest

from ecommerce_agent.tools.contracts import ToolDefinition, to_json_object
from ecommerce_agent.tools.errors import DuplicateToolRegistrationError
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool


class StatefulDefinitionTool(StubTool):
    def __init__(self) -> None:
        super().__init__("stable_tool")
        self.definition_reads = 0

    @property
    def definition(self) -> ToolDefinition:
        self.definition_reads += 1
        return ToolDefinition(
            name="stable_tool",
            description=f"Definition read {self.definition_reads}.",
            input_schema=to_json_object(
                {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                }
            ),
            read_only=self.definition_reads == 1,
        )


def test_registry_resolves_exact_name_and_lists_definitions_in_name_order() -> None:
    zebra = StubTool("zebra_tool")
    alpha = StubTool("alpha_tool")

    registry = ToolRegistry([zebra, alpha])

    assert registry.get("alpha_tool") is alpha
    assert registry.get("Alpha_Tool") is None
    assert registry.get("missing_tool") is None
    assert tuple(definition.name for definition in registry.definitions()) == (
        "alpha_tool",
        "zebra_tool",
    )
    assert all(not definition.read_only for definition in registry.definitions())


def test_registry_rejects_duplicate_names_instead_of_overwriting() -> None:
    with pytest.raises(DuplicateToolRegistrationError) as captured:
        ToolRegistry([StubTool("same_name"), StubTool("same_name")])

    assert captured.value.tool_name == "same_name"
    assert str(captured.value) == "Duplicate tool registration: same_name"


def test_registry_captures_each_definition_once_and_never_drifts() -> None:
    tool = StatefulDefinitionTool()
    registry = ToolRegistry([tool])

    first = registry.definitions()
    second = registry.definitions()

    assert tool.definition_reads == 1
    assert first == second
    assert first[0].description == "Definition read 1."
    assert first[0].read_only is True
