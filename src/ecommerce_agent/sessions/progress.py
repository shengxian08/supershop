"""Pure, allowlisted progress data shared by persistence, orchestration and transport."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ecommerce_agent.agent.models.usage import RunUsage

type Stage = Literal[
    "queued", "model", "tool", "finalizing", "cancelling", "succeeded", "failed", "interrupted"
]
type SafeToolName = Literal[
    "get_order",
    "get_order_status",
    "search_products",
    "get_product_detail",
    "get_cart",
    "search_products_filtered",
    "compare_products",
    "quote_purchase_plan",
    "search_policy",
    "get_aftersales_context",
    "prepare_aftersales_request",
    "get_merchant_overview",
    "list_customer_orders",
    "propose_order_dispatch_batch",
]
SAFE_TOOLS = frozenset(
    {
        "get_order",
        "get_order_status",
        "search_products",
        "get_product_detail",
        "get_cart",
        "search_products_filtered",
        "compare_products",
        "quote_purchase_plan",
        "search_policy",
        "get_aftersales_context",
        "prepare_aftersales_request",
        "get_merchant_overview",
        "list_customer_orders",
        "propose_order_dispatch_batch",
    }
)


class Progress(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    stage: Stage
    model_step_count: int = Field(ge=0, le=1000, strict=True)
    tool_call_count: int = Field(ge=0, le=1000, strict=True)
    tool_name: SafeToolName | None = None
    usage: RunUsage
