from typing import Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from ecommerce_agent.presentation.models import Presentation

MAX_DISPLAY_BYTES = 16_384
MAX_RUN_DISPLAY_BYTES = 262_144
MAX_PAGE_BYTES = 65_536
type StepTool = Literal[
    "list_customer_orders",
    "get_cart",
    "propose_cart_change",
    "search_products",
    "get_product_detail",
    "get_order",
    "get_order_status",
    "list_managed_products",
    "get_managed_product",
    "propose_catalog_change",
    "propose_image_task",
    "list_managed_orders",
    "propose_order_dispatch",
    "propose_order_dispatch_batch",
    "unknown",
    "search_products_filtered",
    "compare_products",
    "quote_purchase_plan",
    "search_policy",
    "get_aftersales_context",
    "prepare_aftersales_request",
    "get_merchant_overview",
    "get_managed_refund",
    "get_managed_order",
]
type StepAccess = Literal["customer", "catalog", "manager"]
type StepError = Literal[
    "timeout",
    "invalid_input",
    "forbidden",
    "not_found",
    "conflict",
    "capacity",
    "unavailable",
    "invalid_result",
    "unknown_tool",
    "failed",
    "interrupted",
]
type FieldKey = Literal[
    "intent",
    "query_reused",
    "wearing_style",
    "max_price_minor",
    "min_price_minor",
    "max_weight_g",
    "min_battery_hours",
    "noise_cancelling",
    "available_only",
    "currency",
    "quantity",
    "user_message",
    "history_messages",
    "available_tools",
    "response_type",
    "query",
    "limit",
    "offset",
    "page",
    "product_id",
    "order_id",
    "proposal_id",
    "revision",
    "order_no",
    "refund_id",
    "case_id",
    "state",
    "submitted",
    "recovery_available",
    "requires_confirmation",
    "order_status",
    "case_status",
    "amount_minor",
    "sku",
    "name",
    "description",
    "price_minor",
    "total_amount_minor",
    "status",
    "version",
    "expected_version",
    "has_unpublished_changes",
    "operation",
    "images",
    "prompt",
    "input_asset_ids",
    "size",
    "quality",
    "output_format",
    "background",
    "carrier",
    "tracking_number",
    "shipment_status",
    "unit_price_minor",
    "line_total_minor",
    "model",
    "requires_explicit_confirmation",
    "has_more",
    "returned_count",
    "created_at",
    "subtotal_minor",
    "stock_sufficient",
    "source",
    "title",
    "text",
    "observed_at",
    "reason",
    "kind",
    "count",
    "capped",
]


class ClosedModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class DisplayField(ClosedModel):
    key: FieldKey
    value: StrictStr | StrictInt | StrictBool | None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")

    @model_validator(mode="after")
    def bounded_value(self) -> Self:
        if isinstance(self.value, str) and len(self.value) > 2000:
            raise ValueError("Display field exceeds the limit")
        if type(self.value) is int and abs(self.value) > 9_007_199_254_740_991:
            raise ValueError("Display number exceeds the limit")
        if self.currency is not None and self.key not in {
            "price_minor",
            "total_amount_minor",
            "amount_minor",
            "unit_price_minor",
            "line_total_minor",
        }:
            raise ValueError("Currency belongs to an amount")
        return self


class DisplayRecord(ClosedModel):
    fields: tuple[DisplayField, ...] = Field(max_length=24)


class ProposalLink(ClosedModel):
    kind: Literal["catalog", "image", "dispatch", "cart", "aftersale"]
    proposal_id: UUID


class StepDisplay(ClosedModel):
    input: tuple[DisplayField, ...] = Field(default=(), max_length=24)
    output: tuple[DisplayRecord, ...] = Field(default=(), max_length=21)
    presentation: Presentation | None = None
    proposal: ProposalLink | None = None
    truncated: bool = False

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if len(self.model_dump_json().encode("utf-8")) > MAX_DISPLAY_BYTES:
            raise ValueError("Step display exceeds the limit")
        return self


class StepEvent(ClosedModel):
    sequence: int = Field(strict=True, ge=1, le=2000)
    model_step: int = Field(strict=True, ge=1, le=1000)
    kind: Literal["model", "tool"]
    tool_name: StepTool | None = None
    status: Literal["running", "succeeded", "failed"]
    duration_ms: int | None = Field(default=None, strict=True, ge=0, le=86_400_000)
    error: StepError | None = None
    display: StepDisplay = Field(default_factory=StepDisplay)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.sequence != self.model_step * 2 - (self.kind == "model"):
            raise ValueError("Invalid step sequence")
        if (self.kind == "tool") != (self.tool_name is not None):
            raise ValueError("Invalid tool step")
        if (self.status == "running") != (self.duration_ms is None):
            raise ValueError("Invalid step duration")
        if (self.status == "failed") != (self.error is not None):
            raise ValueError("Invalid step error")
        return self


class StepView(ClosedModel):
    sequence: int = Field(strict=True, ge=1, le=2000)
    model_step: int = Field(strict=True, ge=1, le=1000)
    kind: Literal["model", "tool"]
    tool_name: StepTool | None
    status: Literal["running", "succeeded", "failed", "interrupted"]
    started_at: AwareDatetime
    completed_at: AwareDatetime | None
    duration_ms: int | None
    error: StepError | None
    display: StepDisplay


class StepPage(ClosedModel):
    version: Literal[1] = 1
    run_id: UUID
    run_status: Literal["running", "succeeded", "failed", "interrupted"]
    access_role: Literal["catalog_editor", "catalog_manager"] | None
    items: tuple[StepView, ...] = Field(max_length=20)
    has_more: bool
    next_after: int | None


def display_cost(display: StepDisplay) -> int:
    """Budget variable business content; fixed empty envelopes are bounded by step count."""
    return max(
        0,
        len(display.model_dump_json().encode("utf-8"))
        - len(StepDisplay(truncated=True).model_dump_json().encode("utf-8")),
    )
