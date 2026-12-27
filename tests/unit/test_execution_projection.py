from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.execution.models import DisplayField, StepDisplay
from ecommerce_agent.execution.projection import safe_tool, tool_access, tool_input, tool_output
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess


def request(name: str, arguments: dict[str, object]) -> ToolCallRequest:
    return ToolCallRequest.model_validate(
        {"tool_call_id": "private-call-id", "name": name, "arguments": arguments}
    )


def test_managed_order_trace_has_safe_identity_item_and_latest_shipment_facts() -> None:
    name = "get_managed_order"
    output = {
        "order_id": str(uuid4()),
        "order_no": "ORDER-1",
        "status": "shipped",
        "currency": "CNY",
        "total_amount_minor": 19900,
        "items": [
            {
                "product_id": str(uuid4()),
                "sku": "SKU-1",
                "name": "Product",
                "quantity": 1,
                "unit_price_minor": 19900,
                "line_total_minor": 19900,
                "currency": "CNY",
            }
        ],
        "items_has_more": False,
        "shipment": {"status": "in_transit", "carrier": "Express", "tracking_number": "TRACK1"},
    }
    assert safe_tool(name) == name and tool_access(name) == "manager"
    call = request(name, {"order_no": "ORDER-1"})
    display = tool_output(call, success(name, output))
    assert {field.key: field.value for field in display.input} == {
        "order_no": "ORDER-1",
        "order_id": None,
    }
    facts = {field.key: field.value for field in display.output[0].fields}
    assert facts["order_id"] == output["order_id"] and facts["shipment_status"] == "in_transit"
    assert facts["carrier"] == "Express" and facts["tracking_number"] == "TRACK1"
    item = {field.key: field.value for field in display.output[1].fields}
    assert item["unit_price_minor"] == 19900 and item["quantity"] == 1
    for extra in (
        {"shipping": {"phone": "PRIVATE"}},
        {"customer_id": "PRIVATE"},
        {"transaction_id": "PRIVATE"},
        {"review_note": "PRIVATE"},
    ):
        invalid = tool_output(call, success(name, {**output, **extra}))
        assert (
            not invalid.output and invalid.truncated and "PRIVATE" not in invalid.model_dump_json()
        )


@pytest.mark.parametrize("by_order", [False, True])
def test_managed_refund_input_is_safe_named_manager_step_with_nullable_identity(
    by_order: bool,
) -> None:
    identifier = str(uuid4())
    name = "get_managed_refund"
    call = request(
        name,
        {
            "refund_id": None if by_order else identifier,
            "order_no": "ORDER-1" if by_order else None,
        },
    )
    assert safe_tool(name) == name and tool_access(name) == "manager"
    assert {field.key: field.value for field in tool_input(call).input} == {
        "refund_id": None if by_order else identifier,
        "order_no": "ORDER-1" if by_order else None,
    }
    assert not tool_input(request(name, {"refund_id": None, "order_no": None})).input
    assert not tool_input(request(name, {"refund_id": identifier, "order_no": "ORDER-1"})).input


def test_managed_refund_output_contains_only_validated_safe_business_facts() -> None:
    name = "get_managed_refund"
    output = {
        "refund_id": str(uuid4()),
        "case_id": str(uuid4()),
        "order_no": "ORDER-1",
        "amount_minor": 12900,
        "currency": "CNY",
        "state": "review",
        "case_status": "review",
        "order_status": "refund_pending",
        "submitted": True,
        "recovery_available": True,
        "requires_confirmation": True,
    }
    call = request(name, {"refund_id": output["refund_id"], "order_no": None})
    display = tool_output(call, success(name, output))
    assert len(display.output) == 1
    assert {field.key: field.value for field in display.output[0].fields} == output
    amount = next(field for field in display.output[0].fields if field.key == "amount_minor")
    assert amount.currency == "CNY"
    for extra in (
        {"transaction_id": "PRIVATE_TRANSACTION"},
        {"reason": "PRIVATE_REVIEW_REASON"},
        {"notification_body": "PRIVATE_NOTIFICATION"},
        {"state": "approved"},
    ):
        malformed = tool_output(call, success(name, {**output, **extra}))
        assert not malformed.output and malformed.truncated
        assert "PRIVATE" not in malformed.model_dump_json()


def test_merchant_overview_has_typed_trace_counts_without_financial_claims() -> None:
    from ecommerce_agent.commerce.merchant_overview import ATTENTION_KINDS

    name = "get_merchant_overview"
    output = {
        "version": 1,
        "snapshot_at": "2026-10-04T00:00:00Z",
        "buckets": [
            {"kind": kind, "count": i, "capped": False} for i, kind in enumerate(ATTENTION_KINDS)
        ],
    }
    assert safe_tool(name) == name and tool_access(name) == "manager"
    display = tool_output(request(name, {}), success(name, output))
    assert len(display.output) == 6
    assert display.output[0].fields[0].value == output["snapshot_at"]
    assert display.output[3].fields[1].value == 2
    assert "total_amount" not in display.model_dump_json()
    malformed = tool_output(request(name, {}), success(name, {**output, "financial_total": 500}))
    assert not malformed.output and malformed.truncated


def test_search_input_is_normalized_and_unknown_extra_authority_is_not_saved() -> None:
    result = tool_input(request("search_products", {"query": " 耳机 ", "limit": 20, "offset": 0}))
    assert result.input[0] == DisplayField(key="query", value="耳机")
    assert "private-call-id" not in result.model_dump_json()
    invalid = tool_input(
        request(
            "search_products",
            {"query": "耳机", "limit": 20, "offset": 0, "tenant_id": str(uuid4())},
        )
    )
    assert invalid.input == ()
    assert tool_input(request("evil_secret_tool", {"secret": "PRIVATE"})).input == ()


def test_proposal_uses_actual_result_identifier_and_permission_tier() -> None:
    identity = uuid4()
    call = request(
        "propose_image_task",
        {
            "operation": "generate",
            "prompt": "耳机主图",
            "input_asset_ids": [],
            "size": "1024x1024",
            "quality": "high",
            "output_format": "png",
            "background": "opaque",
        },
    )
    result = ToolSuccess.model_validate(
        {
            "tool_call_id": "private",
            "tool_name": call.name,
            "output": {
                "proposal_id": str(identity),
                "status": "pending",
                "operation": "generate",
                "model": "image-test",
                "expires_at": "2026-09-13T00:00:00Z",
                "requires_explicit_confirmation": True,
            },
        }
    )
    display = tool_output(call, result)
    assert display.proposal is not None and display.proposal.proposal_id == identity
    assert display.proposal.kind == "image"
    assert tool_access(call.name) == "catalog"
    assert tool_access("propose_order_dispatch") == "manager"
    assert tool_access("get_order") == "customer"


def test_display_has_closed_fields_and_a_real_byte_limit() -> None:
    with pytest.raises(ValidationError):
        StepDisplay.model_validate({"raw_arguments": {"secret": "PRIVATE"}})
    with pytest.raises(ValidationError):
        DisplayField.model_validate({"key": "password", "value": "PRIVATE"})
    with pytest.raises(ValidationError):
        StepDisplay(
            input=tuple(DisplayField(key="description", value="中" * 2000) for _ in range(3))
        )


def success(name: str, output: dict[str, object]) -> ToolSuccess:
    return ToolSuccess.model_validate(
        {"tool_call_id": "private", "tool_name": name, "output": output}
    )


@pytest.mark.parametrize(
    ("name", "arguments", "output", "kind"),
    [
        (
            "search_products",
            {"query": "耳机", "limit": 20, "offset": 0},
            {"items": [], "has_more": False, "next_offset": None},
            "product_search",
        ),
        (
            "get_product_detail",
            {"product_id": str(uuid4())},
            {
                "product_id": str(uuid4()),
                "sku": "SKU",
                "name": "耳机",
                "description": "test",
                "price_minor": 29900,
                "currency": "CNY",
                "secret": "PRIVATE",
            },
            "product_detail",
        ),
        (
            "get_order",
            {"order_no": "O1"},
            {
                "order_no": "O1",
                "status": "paid",
                "created_at": "2026-09-13T00:00:00Z",
                "currency": None,
                "total_amount_minor": None,
                "items": [],
                "items_has_more": False,
            },
            "order_detail",
        ),
        (
            "get_order_status",
            {"order_no": "O1"},
            {"order_no": "O1", "status": "paid", "shipment": None},
            "order_status",
        ),
    ],
)
def test_all_customer_tools_use_actual_typed_results(
    name: str, arguments: dict[str, object], output: dict[str, object], kind: str
) -> None:
    display = tool_output(request(name, arguments), success(name, output))
    assert display.input and display.presentation is not None
    assert display.presentation.blocks[0].kind == kind
    assert "PRIVATE" not in display.model_dump_json()


@pytest.mark.parametrize("name", ["list_managed_products", "list_managed_orders"])
def test_merchant_lists_normalize_cursors_and_bound_multiple_records(name: str) -> None:
    product = {
        "product_id": str(uuid4()),
        "sku": "SKU",
        "name": "中" * 2000,
        "status": "draft",
        "version": 1,
        "has_unpublished_changes": True,
    }
    order = {
        "order_id": str(uuid4()),
        "order_no": "O1",
        "status": "paid",
        "currency": "CNY",
        "total_amount_minor": 25900,
        "created_at": "2026-09-13T00:00:00Z",
    }
    row = product if name == "list_managed_products" else order
    call = request(name, {"cursor": "PRIVATE_CURSOR"})
    # Managed orders require UUID cursors; invalid input must never be copied.
    if name == "list_managed_orders":
        call = request(name, {"cursor": None})
    display = tool_output(
        call,
        success(name, {"items": [row] * 20, "has_more": True, "next_cursor": "PRIVATE_CURSOR"}),
    )
    assert display.input and len(display.output) > 1
    assert len(display.model_dump_json().encode()) <= 16384
    assert "PRIVATE_CURSOR" not in display.model_dump_json()
    if name == "list_managed_products":
        assert display.truncated and len(display.output) < 21
    else:
        assert len(display.output) == 21
        amount = next(f for f in display.output[1].fields if f.key == "total_amount_minor")
        assert amount.value == 25900 and amount.currency == "CNY"
    empty = tool_output(
        request(name, {"cursor": None}),
        success(name, {"items": [], "has_more": False, "next_cursor": None}),
    )
    assert empty.output[0].fields[0].value == 0


def test_managed_detail_projects_working_price_without_internal_revisions() -> None:
    identity = str(uuid4())
    product = {
        "product_id": identity,
        "sku": "SKU",
        "name": "耳机",
        "description": "中" * 2500,
        "price_minor": 32900,
        "currency": "CNY",
        "status": "draft",
        "version": 2,
        "draft_revision": 2,
        "published_revision": None,
        "has_unpublished_changes": True,
        "created_at": "2026-09-13T00:00:00Z",
        "updated_at": "2026-09-13T00:00:00Z",
        "archived_at": None,
        "images": [],
    }
    display = tool_output(
        request("get_managed_product", {"product_id": identity}),
        success("get_managed_product", {"product": product}),
    )
    assert display.truncated and display.output
    assert "draft_revision" not in display.model_dump_json()
    assert next(f for f in display.output[0].fields if f.key == "price_minor").value == 32900


@pytest.mark.parametrize(
    ("name", "kind", "arguments", "extra"),
    [
        (
            "propose_catalog_change",
            "catalog",
            {
                "operation": "publish",
                "product_id": str(uuid4()),
                "expected_version": 2,
                "sku": None,
                "content": None,
            },
            {"operation": "publish"},
        ),
        (
            "propose_order_dispatch",
            "dispatch",
            {"order_id": str(uuid4()), "carrier": " 顺丰 ", "tracking_number": "SF123"},
            {"order_no": "O1"},
        ),
    ],
)
def test_catalog_and_dispatch_links_are_exact(
    name: str, kind: str, arguments: dict[str, object], extra: dict[str, object]
) -> None:
    identity = uuid4()
    display = tool_output(
        request(name, arguments),
        success(
            name,
            {
                "proposal_id": str(identity),
                "status": "pending",
                "expires_at": "2026-09-13T00:00:00Z",
                "requires_explicit_confirmation": True,
                **extra,
            },
        ),
    )
    assert display.input and display.proposal is not None
    assert display.proposal.kind == kind and display.proposal.proposal_id == identity
    assert any(
        f.key == "requires_explicit_confirmation" and f.value is True
        for f in display.output[0].fields
    )


def test_failure_never_copies_raw_exception_and_large_query_snapshot_is_marked() -> None:
    from ecommerce_agent.tools.contracts import ToolError, ToolFailure

    call = request("get_product_detail", {"product_id": str(uuid4())})
    failed = tool_output(
        call,
        ToolFailure(
            tool_call_id="private",
            tool_name=call.name,
            error=ToolError(code="FAILED", message="PRIVATE_EXCEPTION"),
        ),
    )
    assert failed.proposal is None and failed.presentation is None and not failed.output
    assert "PRIVATE_EXCEPTION" not in failed.model_dump_json()
    from tests.sessions.test_presentation import product

    large = tool_output(call, product("中" * 7000))
    assert large.truncated and large.presentation is None and large.input
