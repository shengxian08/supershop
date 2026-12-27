from collections.abc import Mapping
from uuid import uuid4

import pytest

from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.sessions.models import FinishRunCommand, RunStatus
from ecommerce_agent.tools.contracts import ToolError, ToolFailure, ToolSuccess, to_json_value


def product(description: str = "商品") -> ToolSuccess:
    return ToolSuccess(
        tool_call_id="p",
        tool_name="get_product_detail",
        output=to_json_value(
            {
                "product_id": str(uuid4()),
                "sku": "SKU",
                "name": "耳机",
                "description": description,
                "price_minor": 29900,
                "currency": "CNY",
                "secret": "never show",
            }
        ),
    )


def test_published_photos_survive_tool_to_presentation_projection() -> None:
    asset_id = str(uuid4())
    source = product()
    assert isinstance(source.output, Mapping)
    images = [{"asset_id": asset_id, "alt": "Headphone photograph"}]
    snapshot = project_results((ToolSuccess(
        tool_call_id="photo", tool_name="get_product_detail",
        output=to_json_value({**dict(source.output), "images": images}),
    ),))
    assert snapshot is not None
    assert snapshot.model_dump(mode="json")["blocks"][0]["data"]["images"] == images


def test_restored_legacy_product_preserves_unknown_image_metadata() -> None:
    snapshot = project_results((product(),))
    assert snapshot is not None
    restored = Presentation.model_validate(snapshot.model_dump(mode="json"))
    assert restored.model_dump(mode="json")["blocks"][0]["data"]["images"] is None


def test_photo_galleries_do_not_discard_an_entire_search_page() -> None:
    source = product()
    assert isinstance(source.output, Mapping)
    images = [{"asset_id": str(uuid4()), "alt": "a" * 199} for _ in range(8)]
    snapshot = project_results((ToolSuccess(
        tool_call_id="gallery", tool_name="search_products",
        output=to_json_value({
            "items": [{**dict(source.output), "product_id": str(uuid4()), "images": images}
                      for _ in range(20)],
            "has_more": False, "next_offset": None,
        }),
    ),))
    assert snapshot is not None and len(snapshot.blocks) == 1
    data = snapshot.model_dump(mode="json")["blocks"][0]["data"]
    assert len(data["items"]) == 20
    assert all(item["images"] == images[:1] for item in data["items"])


def test_task_search_and_compare_preserve_requeryable_product_identifiers() -> None:
    from ecommerce_agent.agent.models.references import EMPTY_REFERENCES
    from ecommerce_agent.sessions.reference_projection import project_references

    source = product()
    assert isinstance(source.output, Mapping)
    for name in ("search_products_filtered", "compare_products"):
        snapshot = project_results(
            (
                ToolSuccess(
                    tool_call_id="filter",
                    tool_name=name,
                    output=to_json_value(
                        {
                            "items": [dict(source.output)],
                            "has_more": False,
                            "observed_at": "2026-10-04T00:00:00Z",
                        }
                    ),
                ),
            )
        )
        assert snapshot is not None
        refs = project_references(EMPTY_REFERENCES, snapshot)
        assert (
            len(refs.product_ids) == 1 and str(refs.product_ids[0]) == source.output["product_id"]
        )


def test_projection_allowlists_orders_and_preserves_missing_values() -> None:
    result = project_results(
        (
            product(),
            ToolSuccess(
                tool_call_id="o",
                tool_name="get_order",
                output=to_json_value(
                    {
                        "order_no": "O1",
                        "status": "paid",
                        "created_at": "2026-09-12T00:00:00Z",
                        "currency": None,
                        "total_amount_minor": None,
                        "items": [],
                        "items_has_more": False,
                    }
                ),
            ),
            ToolSuccess(
                tool_call_id="s",
                tool_name="search_products",
                output=to_json_value({"items": [], "has_more": False, "next_offset": None}),
            ),
            ToolSuccess(
                tool_call_id="l",
                tool_name="get_order_status",
                output=to_json_value({"order_no": "O1", "status": "paid", "shipment": None}),
            ),
        )
    )
    assert result is not None
    body = result.model_dump(mode="json")
    assert [b["kind"] for b in body["blocks"]] == [
        "product_detail",
        "order_detail",
        "product_search",
        "order_status",
    ]
    assert body["blocks"][1]["data"]["total_amount_minor"] is None
    assert "never show" not in result.model_dump_json()
    assert not result.truncated


def test_projection_ignores_failures_unknown_tools_and_invalid_data() -> None:
    assert (
        project_results(
            (
                ToolFailure(
                    tool_call_id="f",
                    tool_name="get_order",
                    error=ToolError(code="NOT_FOUND", message="private failure"),
                ),
                ToolSuccess(
                    tool_call_id="u", tool_name="unknown", output=to_json_value({"secret": "x"})
                ),
                ToolSuccess(
                    tool_call_id="i", tool_name="get_order", output=to_json_value({"invalid": True})
                ),
            )
        )
        is None
    )


def test_projection_budget_keeps_whole_fitting_blocks_and_marks_truncated() -> None:
    result = project_results((product("中" * 12000), product()))
    assert result is not None and result.truncated
    assert len(result.blocks) == 1
    assert len(result.model_dump_json().encode("utf-8")) <= 32768


def test_failed_run_rejects_presentation() -> None:
    with pytest.raises(ValueError):
        FinishRunCommand(
            uuid4(),
            RunStatus.FAILED,
            1,
            0,
            presentation=Presentation(version=1, blocks=(), truncated=False),
        )


def test_portfolio_purchase_projection_exposes_only_order_navigation_data() -> None:
    order_id = uuid4()
    product_id = uuid4()
    result = project_results(
        (
            ToolSuccess(
                tool_call_id="buy",
                tool_name="portfolio_buy_now",
                output=to_json_value(
                    {
                        "order_id": str(order_id),
                        "order_no": "EC-DEMO",
                        "status": "pending_payment",
                        "product_id": str(product_id),
                        "quantity": 1,
                        "total_amount_minor": 29900,
                        "currency": "CNY",
                        "secret": "hidden",
                    }
                ),
            ),
        )
    )
    assert result is not None
    assert result.blocks[0].kind == "portfolio_purchase"
    assert result.blocks[0].data.order_id == order_id
    assert "secret" not in result.model_dump_json()
