"""Documented price changes survive the default merchant task routing."""
# ruff: noqa: RUF001 -- localized merchant prompts and approved Demo copy.

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.commerce.proposals import (
    CatalogProposal,
    CatalogProposalRepository,
    CatalogProposalService,
)
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CATALOG_PROMPT,
    PORTFOLIO_MERCHANT,
    PORTFOLIO_PRODUCT_ID,
)
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.tools.adapters.propose_catalog_change import ProposeCatalogChangeTool
from ecommerce_agent.tools.contracts import ToolContext
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_portfolio_cart_failure import ReadTool


@pytest.mark.asyncio
@pytest.mark.parametrize(("prompt", "expected_price", "copy_edit"), [
    (PORTFOLIO_CATALOG_PROMPT, 32_900, False),
    ("  " + PORTFOLIO_CATALOG_PROMPT + "\n", 32_900, False),
    ("优化青岚降噪耳机的文案，准备商品修改提案。", 29_900, True),
])
async def test_default_merchant_proposal_preserves_the_requested_price_and_other_content(
    prompt: str, expected_price: int, copy_edit: bool,
) -> None:
    repository = Mock(spec=CatalogProposalRepository)
    repository.propose = AsyncMock(return_value=Mock(
        spec=CatalogProposal, proposal_id=uuid4(), status="pending", input=Mock(operation="update"),
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
    ))
    description = "沉浸聆听日常声音。"
    image_id = str(uuid4())
    product = ReadTool("get_managed_product", output={"product": {
        "product_id": str(PORTFOLIO_PRODUCT_ID), "version": 3, "sku": "QL-ANC-01",
        "name": "青岚降噪耳机", "description": description,
        "price_minor": 29_900, "currency": "CNY", "category": "digital",
        "images": ({"asset_id": image_id, "alt": "耳机"},),
    }})

    async def authorized(context: ToolContext) -> bool:
        return context.actor == PORTFOLIO_MERCHANT

    runtime = AgentRuntime(
        model_provider=PortfolioDemoProvider(), context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(ToolRegistry((
            product, ProposeCatalogChangeTool(CatalogProposalService(repository)),
        )), ToolExecutorOptions(1, 16_384), task_authorizer=authorized),
        options=AgentRuntimeOptions(6, 4, 10, 2, 16_384),
    )
    run_id = uuid4()
    result = await runtime.run(
        run_id=run_id, user_message=prompt, task_mode="merchant_ops",
        tool_context=ToolContext(PORTFOLIO_MERCHANT, trace_id=uuid4(), run_id=run_id),
    )
    assert isinstance(result, AgentRunSuccess)
    assert repository.propose.await_count == 1
    proposed = repository.propose.call_args.args[3]
    assert proposed.operation == "update"
    assert proposed.product_id == PORTFOLIO_PRODUCT_ID and proposed.expected_version == 3
    assert proposed.content.price_minor == expected_price
    assert proposed.content.description == (
        description + " 公开演示内容建议、请由商家核对。" if copy_edit else description
    )
    assert proposed.content.name == "青岚降噪耳机"
    assert proposed.content.currency == "CNY" and proposed.content.category == "digital"
    assert str(proposed.content.images[0].asset_id) == image_id
    assert proposed.content.images[0].alt == "耳机"
    if not copy_edit:
        assert result.workflow is not None and any(step.proposal for step in result.workflow.steps)
