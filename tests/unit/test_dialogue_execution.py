from ecommerce_agent.execution.projection import safe_tool, tool_input
from ecommerce_agent.tools.contracts import ToolCallRequest


def test_order_list_has_actual_safe_name_and_page_information() -> None:
    assert safe_tool("list_customer_orders") == "list_customer_orders"
    shown = tool_input(
        ToolCallRequest(tool_call_id="orders", name="list_customer_orders", arguments={})
    )
    assert any(f.key == "page" and f.value == "first" for f in shown.input)


def test_safe_execution_shows_the_effective_wearing_and_price_conditions() -> None:
    shown = tool_input(
        ToolCallRequest(
            tool_call_id="products",
            name="search_products_filtered",
            arguments={
                "query": "耳机",
                "wearing_style": "in_ear",
                "max_price_minor": 30000,
                "currency": "CNY",
            },
        )
    )
    values = {f.key: f.value for f in shown.input}
    assert values["wearing_style"] == "in_ear" and values["max_price_minor"] == 30000
