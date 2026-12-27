# ruff: noqa: RUF001
import pytest

from ecommerce_agent.agent.models.contracts import SystemMessage
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime_semantic_v16 import call, final, metadata, run


@pytest.mark.asyncio
async def test_tool_correction_explains_schema_field_without_echoing_invalid_value() -> None:
    search = StubTool("search_products_filtered", output={"items": (), "has_more": False})
    provider = ScriptedModelProvider([
        call(search.definition.name, "bad", {
            "dialogue": metadata("browse_catalog", unsupported_field="PRIVATE_SENTINEL"),
        }),
        call(search.definition.name, "fixed", {"dialogue": metadata("browse_catalog")}),
    ])
    result = await run(provider, search, message="浏览商品")
    assert isinstance(result, AgentRunSuccess) and len(search.calls) == 1
    system = provider.requests[1].messages[0]
    assert isinstance(system, SystemMessage)
    assert "unsupported_field: extra_forbidden" in system.content
    assert "PRIVATE_SENTINEL" not in system.content
    assert result.model_steps == 2


@pytest.mark.asyncio
async def test_final_correction_explains_which_validation_failed() -> None:
    provider = ScriptedModelProvider([
        final("recommend", dialogue=metadata("recommend", answer_scope="constraints",
              updates={"required_features": ["认证"]},
              evidence={"required_features": "这不是用户原话"})),
        final("recommend", dialogue=metadata("recommend", answer_scope="constraints",
              updates={"required_features": ["认证"]},
              evidence={"required_features": "认证"})),
    ])
    result = await run(provider, message="认证有哪些依据？")
    assert isinstance(result, AgentRunSuccess) and result.model_steps == 2
    system = provider.requests[1].messages[0]
    assert isinstance(system, SystemMessage)
    assert "evidence.required_features must quote the current user" in system.content
    assert "这不是用户原话" not in system.content
    assert "认证" in result.answer and result.tool_calls == 0
