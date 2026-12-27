"""The default conversation flow must retain failed proposal outcomes."""

from collections.abc import Mapping
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import BaseModel, RootModel

from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.commerce.cart_proposals import CartProposalRepository, CartProposalService
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseErrorCode
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CART_PROMPT,
    PORTFOLIO_CUSTOMER,
    PORTFOLIO_PRODUCT_ID,
)
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.adapters.propose_cart_change import ProposeCartChangeTool
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolContext,
    ToolDefinition,
    ToolSuccess,
    to_mutable_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool
from tests.test_agent_task_demo import detail, quote


class ReadTool(StubTool):
    def __init__(self, name: str, *, output: Mapping[str, JsonValue]) -> None:
        super().__init__(name)
        self.output = to_mutable_json_object(output)

    @property
    def definition(self) -> ToolDefinition:
        return super().definition.model_copy(update={"read_only": True})

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue],
    ) -> BaseModel:
        await super().invoke(context=context, arguments=arguments)
        return RootModel(self.output)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["INVALID_PURCHASE", "PURCHASE_STORAGE_UNAVAILABLE"])
async def test_default_cart_proposal_failure_is_not_replaced_by_a_recommendation(
    code: PurchaseErrorCode,
) -> None:
    repository = Mock(spec=CartProposalRepository)
    repository.propose = AsyncMock(side_effect=PurchaseError(code))
    product = detail(PORTFOLIO_PRODUCT_ID, 29_900).result
    current_quote = quote(PORTFOLIO_PRODUCT_ID, 29_900, quantity=2).result
    assert isinstance(product, ToolSuccess) and isinstance(product.output, Mapping)
    assert isinstance(current_quote, ToolSuccess) and isinstance(current_quote.output, Mapping)
    cart = ReadTool("get_cart", output={
        "cart_version": 1, "items": ({"product_id": str(PORTFOLIO_PRODUCT_ID), "quantity": 2},),
        "has_more": False, "next_offset": None,
    })
    tools = (
        ReadTool("get_product_detail", output=dict(product.output)),
        cart,
        ReadTool("quote_purchase_plan", output=dict(current_quote.output)),
        ProposeCartChangeTool(CartProposalService(repository)),
    )
    options = AgentRuntimeOptions(8, 6, 10, 2, 16_384)
    assert options.conversation_enabled is True
    runtime = AgentRuntime(
        model_provider=PortfolioDemoProvider(), context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(ToolRegistry(tools), ToolExecutorOptions(1, 16_384)),
        options=options,
    )
    run_id = uuid4()
    result = await runtime.run(
        run_id=run_id, user_message=PORTFOLIO_CART_PROMPT, task_mode="shopping",
        tool_context=ToolContext(PORTFOLIO_CUSTOMER, trace_id=uuid4(), run_id=run_id),
    )
    assert isinstance(result, AgentRunSuccess)
    assert repository.propose.await_count == 1
    assert repository.propose.call_args.args[3].quantity == 2
    assert "未取得提案创建结果" in result.answer
    assert "推荐" not in result.answer
    assert result.presentation is not None
    task = next(
        block for block in result.presentation.blocks if isinstance(block, TaskOutcomeBlock)
    )
    assert task.data.outcome == "unknown"
    assert task.data.recommended_product_id is None
    assert not task.data.recommendations
    assert result.workflow is not None
    assert all(step.proposal is None for step in result.workflow.steps)
