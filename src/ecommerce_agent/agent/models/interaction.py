"""Bounded UI hints and evidence-based workflow views; neither grants authority."""

import json
import unicodedata
from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from ecommerce_agent.agent.models.tasks import TaskMode

type EntityKind = Literal["product", "order", "aftersale", "refund"]
type WorkflowStatus = Literal[
    "pending", "needs_input", "needs_confirmation", "running", "completed", "failed", "cancelled"
]
type WorkflowKind = Literal[
    "search",
    "product_detail",
    "compare",
    "quote",
    "order_lookup",
    "tracking",
    "cart_change",
    "catalog_change",
    "dispatch",
    "image_task",
    "aftersale_request",
    "refund_lookup",
    "refund_recovery",
]


class InteractionModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class UiEntity(InteractionModel):
    kind: EntityKind
    id: UUID
    label: str | None = Field(default=None, max_length=200)

    @field_validator("label")
    @classmethod
    def clean_label(cls, value: str | None) -> str | None:
        if value is not None and any(unicodedata.category(c).startswith("C") for c in value):
            raise ValueError("Invalid entity label")
        return value


class DispatchWorkflowInput(InteractionModel):
    candidate_snapshot_id: UUID | None = None
    carrier: str | None = Field(default=None, min_length=1, max_length=100)
    operation: Literal["prepare", "refresh_candidates", "next_page"] = "prepare"

    @model_serializer(mode="wrap")
    def compatible_snapshot(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.candidate_snapshot_id is None:
            data.pop("candidate_snapshot_id", None)
        if self.carrier is None:
            data.pop("carrier", None)
        return data

    @field_validator("carrier")
    @classmethod
    def clean_carrier(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value or any(unicodedata.category(c).startswith("C") for c in value):
                raise ValueError("Invalid carrier")
        return value


class DispatchCandidate(InteractionModel):
    order_id: UUID
    order_no: str = Field(min_length=1, max_length=80)
    ordinal: int = Field(ge=1, le=20, strict=True)


class DispatchContext(InteractionModel):
    version: Literal[1] = 1
    revision: int = Field(ge=1, strict=True)
    carrier: str | None = Field(default=None, min_length=1, max_length=100)
    tracking_mode: Literal["synthetic_auto", "manual"]
    candidate_snapshot_id: UUID
    candidates: tuple[DispatchCandidate, ...] = Field(default=(), max_length=20)
    has_more: bool = Field(default=False, strict=True)
    next_cursor: str | None = Field(default=None, max_length=2048)
    selected_order_ids: tuple[UUID, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def unique_candidates(self) -> "DispatchContext":
        if (len({item.order_id for item in self.candidates}) != len(self.candidates)
                or len({item.order_no for item in self.candidates}) != len(self.candidates)
                or tuple(item.ordinal for item in self.candidates)
                != tuple(range(1, len(self.candidates) + 1))
                or len(set(self.selected_order_ids)) != len(self.selected_order_ids)):
            raise ValueError("Invalid dispatch candidate ordering or selection")
        return self


class UiContext(InteractionModel):
    version: Literal[1] = 1
    page: Literal[
        "agent",
        "shop",
        "merchant",
        "purchases",
        "fulfillment",
        "payment-reviews",
        "aftersales",
        "merchant-aftersales",
        "refund-reviews",
        "marketing",
        "reconciliations",
        "reconciliation-reviews",
    ]
    selection: tuple[UiEntity, ...] = Field(default=(), max_length=8)
    candidates: tuple[UiEntity, ...] = Field(default=(), max_length=20)
    truncated: bool = Field(default=False, strict=True)
    candidates_prefix: bool = Field(default=False, strict=True)
    filters: dict[str, str] = Field(default_factory=dict, max_length=8)
    workflow_id: UUID | None = None
    dispatch_input: DispatchWorkflowInput | None = None

    @model_serializer(mode="wrap")
    def compatible_snapshot(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if not self.candidates_prefix:
            data.pop("candidates_prefix", None)
        if self.dispatch_input is None:
            data.pop("dispatch_input", None)
        return data

    @model_validator(mode="after")
    def bounded_context(self) -> "UiContext":
        allowed = {"query", "category", "status", "currency", "min_price", "max_price"}
        if (
            any(
                key not in allowed
                or len(value) > 128
                or any(unicodedata.category(c).startswith("C") for c in value)
                for key, value in self.filters.items()
            )
            or len({(item.kind, item.id) for item in self.selection}) != len(self.selection)
            or len({(item.kind, item.id) for item in self.candidates}) != len(self.candidates)
            or len(json.dumps(self.model_dump(mode="json"), ensure_ascii=False).encode("utf-8"))
            > 8192
        ):
            raise ValueError("Invalid UI context")
        return self


class WorkflowProposal(InteractionModel):
    kind: Literal["catalog", "cart", "dispatch", "image", "aftersale"]
    proposal_id: UUID


class WorkflowAction(InteractionModel):
    kind: Literal["proposal", "resume", "aftersale", "navigate"]
    target: str = Field(max_length=64)
    entity_id: UUID | None = None


class WorkflowStep(InteractionModel):
    id: str = Field(min_length=1, max_length=80)
    kind: WorkflowKind
    title: str = Field(min_length=1, max_length=100)
    status: WorkflowStatus = "pending"
    target: UiEntity | None = None
    operation: str | None = Field(default=None, max_length=40)
    detail: str | None = Field(default=None, max_length=300)
    missing_fields: tuple[str, ...] = Field(default=(), max_length=8)
    proposal: WorkflowProposal | None = None
    action: WorkflowAction | None = None


class WorkflowPlan(InteractionModel):
    version: Literal[1] = 1
    id: UUID
    title: str = Field(min_length=1, max_length=160)
    status: WorkflowStatus = "pending"
    task_mode: TaskMode | None = None
    steps: tuple[WorkflowStep, ...] = Field(min_length=1, max_length=12)
    summary: str | None = Field(default=None, max_length=400)
    clarification: str | None = Field(default=None, max_length=300)
    choices: tuple[UiEntity, ...] = Field(default=(), max_length=8)
    dispatch_context: DispatchContext | None = None

    @model_serializer(mode="wrap")
    def compatible_snapshot(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.dispatch_context is None:
            data.pop("dispatch_context", None)
        return data

    @model_validator(mode="after")
    def bounded_plan(self) -> "WorkflowPlan":
        if len({step.id for step in self.steps}) != len(self.steps):
            raise ValueError("Duplicate workflow steps")
        if (
            len(json.dumps(self.model_dump(mode="json"), ensure_ascii=False).encode("utf-8"))
            > 32768
        ):
            raise ValueError("Workflow exceeds its data budget")
        return self
