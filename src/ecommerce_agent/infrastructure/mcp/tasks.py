"""Official SDK protocol bridge, with independently authorized proposals only."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, TextContent, Tool, ToolAnnotations

from ecommerce_agent.agent.application.task_gateway import TaskToolGateway
from ecommerce_agent.agent.models.tasks import TASK_TOOLS
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext, to_mutable_json_object

REMOTE_TOOLS = frozenset(
    {
        "search_products",
        "get_product_detail",
        "get_cart",
        "search_products_filtered",
        "compare_products",
        "quote_purchase_plan",
        "get_order",
        "get_order_status",
        "search_policy",
        "get_aftersales_context",
        "prepare_aftersales_request",
        "propose_cart_change",
        "list_managed_products",
        "get_managed_product",
        "list_managed_orders",
        "get_merchant_overview",
        "propose_catalog_change",
        "propose_image_task",
    }
)
PROPOSALS = frozenset(
    {
        "propose_cart_change",
        "propose_catalog_change",
        "propose_image_task",
        "prepare_aftersales_request",
    }
)


class CommerceMcpServer(MCPServer[None]):
    def __init__(
        self,
        executor: TaskToolGateway,
        scope_provider: Callable[[Context[None, Any] | None], Awaitable[ToolContext]],
        source_authorizer: Callable[[ToolContext, UUID], Awaitable[bool]] | None = None,
    ) -> None:
        super().__init__(
            "commerce_tasks",
            instructions="Authorized queries and saved proposals. "
            "No execution, payments, refunds, publication or synthetic buying. "
            "Proposal source_run_id must refer to your authorized active task.",
        )
        self.executor, self.scope_provider = executor, scope_provider
        self.source_authorizer = source_authorizer

    async def list_tools(self) -> list[Tool]:
        scope = await self.scope_provider(None)
        if not await self.executor.task_access_allowed(scope):
            return []
        tools: list[Tool] = []
        for definition in self.executor.definitions(scope):
            if definition.name not in REMOTE_TOOLS or (
                scope.task_mode and definition.name not in TASK_TOOLS[scope.task_mode]
            ):
                continue
            schema: dict[str, Any] = json.loads(
                json.dumps(to_mutable_json_object(definition.input_schema))
            )
            if definition.name in PROPOSALS:
                schema["properties"] = {
                    **dict(schema.get("properties") or {}),
                    "source_run_id": {
                        "type": "string",
                        "format": "uuid",
                        "description": "Owned active host task; reauthorized by the application.",
                    },
                }
                schema["required"] = [*list(schema.get("required") or []), "source_run_id"]
            tools.append(
                Tool(
                    name=definition.name,
                    description=definition.description,
                    input_schema=schema,
                    annotations=ToolAnnotations(
                        read_only_hint=definition.name not in PROPOSALS,
                        destructive_hint=False,
                        idempotent_hint=True,
                        open_world_hint=False,
                    ),
                )
            )
        return tools

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[None, Any] | None = None,
    ) -> CallToolResult:
        scope = await self.scope_provider(context)
        names = {d.name for d in self.executor.definitions(scope)} & REMOTE_TOOLS
        if scope.task_mode:
            names &= TASK_TOOLS[scope.task_mode]
        if name not in names or not await self.executor.task_access_allowed(scope):
            return self._denied()
        args = dict(arguments)
        if name in PROPOSALS:
            try:
                run_id = UUID(args.pop("source_run_id"))
            except (ValueError, TypeError, KeyError):
                return self._denied()
            if self.source_authorizer is None or not await self.source_authorizer(scope, run_id):
                return self._denied()
            scope = replace(scope, run_id=run_id)
        result = await self.executor.execute(
            ToolCallRequest(
                tool_call_id=str(uuid4()),
                name=name,
                arguments=args,
            ),
            scope,
        )
        output = result.model_dump(mode="json")
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(output))],
            structured_content=output,
            is_error=result.status == "error",
        )

    @staticmethod
    def _denied() -> CallToolResult:
        return CallToolResult(
            content=[TextContent(type="text", text="TASK_ACCESS_DENIED")], is_error=True
        )
