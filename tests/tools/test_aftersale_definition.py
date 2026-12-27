from unittest.mock import Mock

from ecommerce_agent.commerce.agent_aftersales import AfterSaleAgentService
from ecommerce_agent.tools.adapters.prepare_aftersales import PrepareAfterSaleTool


def test_aftersale_tool_advertises_proposal_and_independent_confirmation() -> None:
    definition = PrepareAfterSaleTool(Mock(spec=AfterSaleAgentService)).definition
    assert definition.name == "prepare_aftersales_request"
    assert "cannot submit" in definition.description
    assert "independently confirm" in definition.description
    assert definition.input_schema["additionalProperties"] is False
