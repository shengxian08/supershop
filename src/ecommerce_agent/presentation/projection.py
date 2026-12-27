"""Project successful known tool observations, independently of the executor."""

from collections.abc import Iterable

from pydantic import TypeAdapter, ValidationError

from ecommerce_agent.presentation.models import Presentation, PresentationBlock
from ecommerce_agent.tools.contracts import ToolExecutionResult, ToolSuccess, to_mutable_json_value

_KINDS = {
    "get_cart": "cart",
    "search_products": "product_search",
    "search_products_filtered": "product_search",
    "compare_products": "product_comparison",
    "quote_purchase_plan": "purchase_quote",
    "list_customer_orders": "customer_orders",
    "get_product_detail": "product_detail",
    "get_order": "order_detail",
    "get_order_status": "order_status",
    "portfolio_buy_now": "portfolio_purchase",
}
_BLOCK_ADAPTER: TypeAdapter[PresentationBlock] = TypeAdapter(PresentationBlock)


def project_results(results: Iterable[ToolExecutionResult]) -> Presentation | None:
    blocks: list[PresentationBlock] = []
    truncated = False
    for result in results:
        if not isinstance(result, ToolSuccess) or result.tool_name not in _KINDS:
            continue
        try:
            data = to_mutable_json_value(result.output)
            if result.tool_name in {"search_products_filtered", "compare_products"} and isinstance(
                data, dict
            ):
                data = {**data, "next_offset": None}
            block = _BLOCK_ADAPTER.validate_python(
                {
                    "kind": _KINDS[result.tool_name],
                    "data": data,
                }
            )
        except ValidationError:
            continue
        try:
            Presentation(blocks=(*blocks, block), truncated=truncated)
        except ValidationError:
            truncated = True
        else:
            blocks.append(block)
    return Presentation(blocks=tuple(blocks), truncated=truncated) if blocks or truncated else None
