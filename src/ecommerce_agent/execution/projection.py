"""Only validated fields from registered business tools become execution UI data."""

from typing import cast

from pydantic import BaseModel, ValidationError

from ecommerce_agent.commerce.agent_aftersales import (
    AfterSaleContext,
    AfterSaleContextInput,
    AfterSaleProposal,
    PolicyResults,
    PolicySearch,
    PrepareAfterSale,
)
from ecommerce_agent.commerce.cart_proposals import CartProposalInput
from ecommerce_agent.commerce.customer_orders import CustomerOrdersQuery
from ecommerce_agent.commerce.dispatch_proposals import (
    DispatchBatchInput,
    DispatchProposalInput,
    PreparedDispatchBatch,
)
from ecommerce_agent.commerce.fulfillment import MerchantOrderPage
from ecommerce_agent.commerce.merchant_overview import MerchantOverview, MerchantOverviewInput
from ecommerce_agent.commerce.shopping import (
    CompareProducts,
    ProductFilter,
    PurchasePlan,
    PurchaseQuote,
)
from ecommerce_agent.execution.models import (
    DisplayField,
    DisplayRecord,
    FieldKey,
    ProposalLink,
    StepAccess,
    StepDisplay,
    StepError,
    StepTool,
)
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.tools.adapters.get_managed_order import ManagedOrderInput, ManagedOrderOutput
from ecommerce_agent.tools.adapters.get_managed_product import (
    ManagedProductArguments,
    ManagedProductOutput,
)
from ecommerce_agent.tools.adapters.get_managed_refund import (
    ManagedRefundInput,
)
from ecommerce_agent.tools.adapters.get_managed_refund import (
    ManagedRefundSummary as ManagedRefundOutput,
)
from ecommerce_agent.tools.adapters.list_managed_orders import ManagedOrdersInput
from ecommerce_agent.tools.adapters.list_managed_products import (
    ManagedProductsArguments,
    ManagedProductsOutput,
)
from ecommerce_agent.tools.adapters.propose_cart_change import ProposedCartOutput
from ecommerce_agent.tools.adapters.propose_catalog_change import (
    ProposedChangeOutput,
    ProposedToolInput,
)
from ecommerce_agent.tools.adapters.propose_image_task import (
    ProposedImageInput,
    ProposedImageOutput,
)
from ecommerce_agent.tools.adapters.propose_order_dispatch import ProposedDispatchOutput
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolExecutionResult,
    ToolSuccess,
    to_mutable_json_value,
)
from ecommerce_agent.tools.schemas.cart import GetCartArguments
from ecommerce_agent.tools.schemas.catalog import GetProductDetailArguments, SearchProductsArguments
from ecommerce_agent.tools.schemas.order import GetOrderArguments
from ecommerce_agent.tools.schemas.order_status import GetOrderStatusArguments

INPUTS: dict[str, type[BaseModel]] = {
    "get_managed_order": ManagedOrderInput,
    "get_managed_refund": ManagedRefundInput,
    "list_customer_orders": CustomerOrdersQuery,
    "get_merchant_overview": MerchantOverviewInput,
    "search_products_filtered": ProductFilter,
    "compare_products": CompareProducts,
    "quote_purchase_plan": PurchasePlan,
    "search_policy": PolicySearch,
    "get_aftersales_context": AfterSaleContextInput,
    "prepare_aftersales_request": PrepareAfterSale,
    "get_cart": GetCartArguments,
    "propose_cart_change": CartProposalInput,
    "search_products": SearchProductsArguments,
    "get_product_detail": GetProductDetailArguments,
    "get_order": GetOrderArguments,
    "get_order_status": GetOrderStatusArguments,
    "list_managed_products": ManagedProductsArguments,
    "get_managed_product": ManagedProductArguments,
    "propose_catalog_change": ProposedToolInput,
    "propose_image_task": ProposedImageInput,
    "list_managed_orders": ManagedOrdersInput,
    "propose_order_dispatch": DispatchProposalInput,
    "propose_order_dispatch_batch": DispatchBatchInput,
}
_INPUT_KEYS: tuple[FieldKey, ...] = (
    "wearing_style",
    "max_price_minor",
    "min_price_minor",
    "max_weight_g",
    "min_battery_hours",
    "noise_cancelling",
    "available_only",
    "currency",
    "quantity",
    "query",
    "limit",
    "offset",
    "product_id",
    "order_no",
    "order_id",
    "refund_id",
    "operation",
    "sku",
    "expected_version",
    "prompt",
    "size",
    "quality",
    "output_format",
    "background",
    "carrier",
    "revision",
    "tracking_number",
    "reason",
)
_PRODUCT_KEYS: tuple[FieldKey, ...] = (
    "product_id",
    "sku",
    "name",
    "description",
    "price_minor",
    "status",
    "version",
    "has_unpublished_changes",
)
_ORDER_KEYS: tuple[FieldKey, ...] = (
    "order_id",
    "order_no",
    "status",
    "total_amount_minor",
    "created_at",
)


def safe_tool(name: str) -> StepTool:
    return cast(StepTool, name) if name in INPUTS else "unknown"


def tool_access(name: str | None) -> StepAccess:
    if name in {
        "list_managed_orders",
        "propose_order_dispatch",
        "propose_order_dispatch_batch",
        "get_merchant_overview",
        "get_managed_refund",
        "get_managed_order",
    }:
        return "manager"
    if name in {
        "list_managed_products",
        "get_managed_product",
        "propose_catalog_change",
        "propose_image_task",
    }:
        return "catalog"
    return "customer"


def fields(
    data: dict[str, object], keys: tuple[FieldKey, ...]
) -> tuple[tuple[DisplayField, ...], bool]:
    result: list[DisplayField] = []
    truncated = False
    for key in keys:
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, (str, int, bool)) and value is not None:
            continue
        if isinstance(value, str) and len(value) > 2000:
            value, truncated = value[:1999] + "…", True
        currency = (
            data.get("currency")
            if key
            in {
                "price_minor",
                "total_amount_minor",
                "amount_minor",
                "unit_price_minor",
                "line_total_minor",
            }
            else None
        )
        result.append(
            DisplayField(
                key=key, value=value, currency=currency if isinstance(currency, str) else None
            )
        )
    return tuple(result), truncated


def _fit(display: StepDisplay, **changes: object) -> StepDisplay:
    try:
        return StepDisplay.model_validate({**display.model_dump(mode="json"), **changes})
    except ValidationError:
        return display.model_copy(update={"truncated": True})


def tool_input(request: ToolCallRequest) -> StepDisplay:
    model = INPUTS.get(request.name)
    if model is None:
        return StepDisplay()
    try:
        data = model.model_validate(to_mutable_json_value(request.arguments)).model_dump(
            mode="json"
        )
        chosen, truncated = fields(data, _INPUT_KEYS)
        if "cursor" in data:
            chosen += (
                DisplayField(key="page", value="continuation" if data["cursor"] else "first"),
            )
        content = data.get("content")
        if isinstance(content, dict):
            content_fields, cut = fields(content, ("name", "description", "price_minor"))
            chosen += content_fields
            truncated |= cut
            images = content.get("images", [])
            chosen += (
                DisplayField(key="images", value=", ".join(str(i["asset_id"]) for i in images)),
            )
        if "input_asset_ids" in data:
            chosen += (
                DisplayField(key="input_asset_ids", value=", ".join(data["input_asset_ids"])),
            )
        display = StepDisplay(truncated=truncated)
        for field in chosen:
            display = _fit(display, input=(*display.input, field))
        return display
    except (ValidationError, ValueError, TypeError, KeyError):
        return StepDisplay()


def tool_output(request: ToolCallRequest, result: ToolExecutionResult) -> StepDisplay:
    display = tool_input(request)
    if not isinstance(result, ToolSuccess) or result.tool_name != request.name:
        return display
    presentation = project_results((result,))
    if presentation is not None:
        return _fit(display, presentation=presentation)
    try:
        raw = to_mutable_json_value(result.output)
        link_models: dict[str, tuple[str, type[BaseModel]]] = {
            "propose_cart_change": ("cart", ProposedCartOutput),
            "propose_catalog_change": ("catalog", ProposedChangeOutput),
            "propose_image_task": ("image", ProposedImageOutput),
            "propose_order_dispatch": ("dispatch", ProposedDispatchOutput),
            "prepare_aftersales_request": ("aftersale", AfterSaleProposal),
        }
        records: list[dict[str, object]] = []
        keys: tuple[FieldKey, ...]
        if request.name in link_models:
            kind, model = link_models[request.name]
            data = model.model_validate(raw).model_dump(mode="json")
            display = _fit(
                display,
                proposal=ProposalLink.model_validate(
                    {"kind": kind, "proposal_id": data["proposal_id"]}
                ),
            )
            records, keys = (
                [data],
                ("status", "operation", "model", "order_no", "requires_explicit_confirmation"),
            )
        elif request.name == "propose_order_dispatch_batch":
            batch = PreparedDispatchBatch.model_validate(raw)
            input = DispatchBatchInput.model_validate(to_mutable_json_value(request.arguments))
            if tuple(item.order_id for item in batch.items) != input.order_ids:
                raise ValueError("Batch identities differ from the actual request")
            records = []
            for item in batch.items:
                record: dict[str, object] = {"order_id": str(item.order_id), "status": item.status}
                proposal = item.proposal
                if proposal is not None:
                    if (proposal.input.order_id != item.order_id
                            or proposal.input.carrier != input.carrier):
                        raise ValueError("Proposal identity differs from the actual batch")
                    record.update(proposal_id=str(proposal.proposal_id),
                        order_no=proposal.order.order_no, carrier=proposal.input.carrier,
                        tracking_number=proposal.input.tracking_number,
                        requires_explicit_confirmation=proposal.status == "pending")
                records.append(record)
            keys = ("order_id", "order_no", "status", "proposal_id", "carrier", "tracking_number",
                    "requires_explicit_confirmation")
        elif request.name == "get_managed_order":
            data = ManagedOrderOutput.model_validate(raw).model_dump(mode="json")
            header = {
                key: data[key]
                for key in (
                    "order_id",
                    "order_no",
                    "status",
                    "currency",
                    "total_amount_minor",
                )
            }
            header.update(has_more=data["items_has_more"], returned_count=len(data["items"]))
            if data["shipment"] is not None:
                header.update(
                    shipment_status=data["shipment"]["status"],
                    carrier=data["shipment"]["carrier"],
                    tracking_number=data["shipment"]["tracking_number"],
                )
            records = [header, *data["items"]]
            keys = (
                *_ORDER_KEYS,
                "currency",
                "has_more",
                "returned_count",
                "shipment_status",
                "carrier",
                "tracking_number",
                "product_id",
                "sku",
                "name",
                "quantity",
                "unit_price_minor",
                "line_total_minor",
            )
        elif request.name == "get_managed_refund":
            data = ManagedRefundOutput.model_validate(raw).model_dump(mode="json")
            records, keys = (
                [data],
                (
                    "refund_id",
                    "case_id",
                    "order_no",
                    "amount_minor",
                    "currency",
                    "state",
                    "case_status",
                    "order_status",
                    "submitted",
                    "recovery_available",
                    "requires_confirmation",
                ),
            )
        elif request.name == "quote_purchase_plan":
            data = PurchaseQuote.model_validate(raw).model_dump(mode="json")
            records, keys = [data], ("subtotal_minor", "stock_sufficient", "observed_at")
        elif request.name == "get_aftersales_context":
            data = AfterSaleContext.model_validate(raw).model_dump(mode="json")
            records, keys = [data], (*_ORDER_KEYS, "observed_at")
        elif request.name == "get_merchant_overview":
            data = MerchantOverview.model_validate(raw).model_dump(mode="json")
            records = [{"observed_at": data["snapshot_at"]}, *data["buckets"]]
            keys = ("observed_at", "kind", "count", "capped")
        elif request.name == "search_policy":
            data = PolicyResults.model_validate(raw).model_dump(mode="json")
            records, keys = data["items"], ("source", "version", "title", "text")
        elif request.name == "get_managed_product":
            data = ManagedProductOutput.model_validate(raw).model_dump(mode="json")
            records, keys = [data["product"]], _PRODUCT_KEYS
        elif request.name in {"list_managed_products", "list_managed_orders"}:
            page_model = (
                ManagedProductsOutput
                if request.name == "list_managed_products"
                else MerchantOrderPage
            )
            data = page_model.model_validate(raw).model_dump(mode="json")
            summary, _ = fields(
                {"returned_count": len(data["items"]), "has_more": data["has_more"]},
                ("returned_count", "has_more"),
            )
            display = _fit(display, output=(DisplayRecord(fields=summary),))
            records = data["items"]
            keys = _PRODUCT_KEYS if request.name == "list_managed_products" else _ORDER_KEYS
        else:
            return display
        for record in records:
            chosen, cut = fields(record, keys)
            display = _fit(
                display,
                output=(*display.output, DisplayRecord(fields=chosen)),
                truncated=display.truncated or cut,
            )
        return display
    except (ValidationError, ValueError, TypeError, KeyError):
        return display.model_copy(update={"truncated": True})


def tool_error(code: str) -> StepError:
    known: dict[str, StepError] = {
        "UNKNOWN_TOOL": "unknown_tool",
        "TOOL_TIMEOUT": "timeout",
        "INVALID_TOOL_ARGUMENTS": "invalid_input",
        "VALIDATION_ERROR": "invalid_input",
        "TOOL_RESULT_TOO_LARGE": "invalid_result",
        "TOOL_EXECUTION_FAILED": "failed",
        "PURCHASE_FORBIDDEN": "forbidden",
        "CATALOG_FORBIDDEN": "forbidden",
        "ASSET_FORBIDDEN": "forbidden",
        "PURCHASE_NOT_FOUND": "not_found",
        "PRODUCT_NOT_FOUND": "not_found",
        "ORDER_NOT_FOUND": "not_found",
        "PURCHASE_STORAGE_UNAVAILABLE": "unavailable",
        "CATALOG_STORAGE_UNAVAILABLE": "unavailable",
        "ORDER_STATE_CONFLICT": "conflict",
        "PROPOSAL_REQUEST_CONFLICT": "conflict",
    }
    return known.get(code, "failed")
