from uuid import uuid4

import pytest
from mcp import Client

from ecommerce_agent.infrastructure.mcp.tasks import CommerceMcpServer
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolContext
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool


@pytest.mark.asyncio
async def test_independent_protocol_client_sees_only_task_queries_and_proposals() -> None:
    actor = ActorContext(uuid4(), uuid4(), subject="public-fixture")
    context = ToolContext(actor=actor, task_mode="shopping", trace_id=uuid4())

    async def scope(ctx: object) -> ToolContext:
        return context

    executor = ToolExecutor(
        ToolRegistry(
            (
                StubTool("search_products_filtered"),
                StubTool("propose_cart_change"),
                StubTool("portfolio_buy_now"),
                StubTool("confirm_refund"),
            )
        ),
        ToolExecutorOptions(1, 4096),
    )
    server = CommerceMcpServer(executor, scope)
    async with Client(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert names == {"search_products_filtered", "propose_cart_change"}
        result = await client.call_tool("search_products_filtered", {})
        assert result.structured_content is not None
        assert result.structured_content["status"] == "success"
        denied = await client.call_tool("portfolio_buy_now", {})
        assert denied.is_error


@pytest.mark.asyncio
async def test_mcp_rechecks_merchant_permission_before_discovery_and_call() -> None:
    allowed = True

    async def authorize(ctx: ToolContext) -> bool:
        return allowed

    async def scope(ctx: object) -> ToolContext:
        return ToolContext(
            actor=ActorContext(uuid4(), uuid4(), subject="trusted"),
            task_mode="merchant_ops",
            trace_id=uuid4(),
        )

    tool = StubTool("get_managed_product")
    executor = ToolExecutor(
        ToolRegistry((tool,)), ToolExecutorOptions(1, 4096), task_authorizer=authorize
    )
    async with Client(CommerceMcpServer(executor, scope)) as client:
        assert len((await client.list_tools()).tools) == 1
        allowed = False
        assert not (await client.list_tools()).tools
        denied = await client.call_tool("get_managed_product", {})
        assert denied.is_error and not tool.calls
