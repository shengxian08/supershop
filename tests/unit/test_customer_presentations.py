"""Customer blocks use successful public observations and drop unrelated private fields."""

from uuid import uuid4

from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object

AT = "2026-10-10T01:00:00Z"


def product() -> dict[str, object]:
    return {
        "product_id": str(uuid4()),
        "sku": "DEMO",
        "name": "演示耳机",
        "price_minor": 29900,
        "currency": "CNY",
        "available": 3,
        "specifications": {},
        "observed_at": AT,
    }


def test_comparison_is_a_separate_readable_product_block() -> None:
    item = product()
    snapshot = project_results(
        (
            ToolSuccess(
                tool_call_id="compare",
                tool_name="compare_products",
                output=to_json_object({"items": [item], "has_more": False, "observed_at": AT}),
            ),
        )
    )
    assert snapshot is not None and snapshot.blocks[0].kind == "product_comparison"
    assert snapshot.blocks[0].data.items[0].available == 3


def test_quote_projects_integer_subtotals_and_preserves_unknown_fees() -> None:
    snapshot = project_results(
        (
            ToolSuccess(
                tool_call_id="quote",
                tool_name="quote_purchase_plan",
                output=to_json_object(
                    {
                        "lines": [
                            {
                                "product": product(),
                                "quantity": 2,
                                "subtotal_minor": 59800,
                                "stock_sufficient": True,
                            }
                        ],
                        "subtotal_minor": 59800,
                        "currency": "CNY",
                        "stock_sufficient": True,
                        "observed_at": AT,
                        "shipping_minor": None,
                        "discount_minor": None,
                        "total_minor": None,
                        "reserved": False,
                        "requires_revalidation": True,
                    }
                ),
            ),
        )
    )
    assert snapshot is not None and snapshot.blocks[0].kind == "purchase_quote"
    assert snapshot.blocks[0].data.total_minor is None
    assert snapshot.blocks[0].data.lines[0].quantity == 2


def test_customer_order_cards_do_not_copy_shipping_or_other_private_values() -> None:
    first_id, second_id = str(uuid4()), str(uuid4())
    result = ToolSuccess(
        tool_call_id="orders",
        tool_name="list_customer_orders",
        output=to_json_object(
            {
                "items": [
                    {
                        "order_id": str(uuid4()),
                        "order_no": "DEMO-1",
                        "status": "paid",
                        "currency": "CNY",
                        "total_amount_minor": 29900,
                        "created_at": AT,
                        "item_names": ["演示耳机"],
                        "item_products": [
                            {"product_id": first_id, "name": "商品甲", "shipping": "private"},
                            {"product_id": second_id, "name": "商品乙", "phone": "private"},
                        ],
                        "shipping": {"phone": "private"},
                    }
                ],
                "has_more": False,
                "next_cursor": None,
                "observed_at": AT,
            }
        ),
    )
    snapshot = project_results((result,))
    assert snapshot is not None and snapshot.blocks[0].kind == "customer_orders"
    assert "private" not in snapshot.model_dump_json()
    assert snapshot.blocks[0].data.items[0].model_dump(mode="json")["item_products"] == [
        {"product_id": first_id, "name": "商品甲"},
        {"product_id": second_id, "name": "商品乙"},
    ]


def test_legacy_customer_orders_without_product_ids_remain_displayable() -> None:
    snapshot = project_results((ToolSuccess(
        tool_call_id="orders-old",
        tool_name="list_customer_orders",
        output=to_json_object({
            "items": [{
                "order_id": str(uuid4()), "order_no": "OLD-1", "status": "paid",
                "currency": "CNY", "total_amount_minor": 29900, "created_at": AT,
                "item_names": ["旧快照商品"],
            }],
            "has_more": False, "next_cursor": None, "observed_at": AT,
        }),
    ),))
    assert snapshot is not None and snapshot.blocks[0].kind == "customer_orders"
    assert snapshot.blocks[0].data.items[0].item_names == ("旧快照商品",)
    assert snapshot.blocks[0].data.items[0].item_products is None
