"""Bounded explanation choices, never permission to read or mutate a product."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ecommerce_agent.agent.models.dialogue import FactReference

type DifferenceField = Literal["price_minor", "weight_g", "battery_hours"]
type UnknownComparisonField = Literal[
    "weight_g",
    "battery_hours",
    "noise_cancelling",
    "wearing_style",
    "use_cases",
    "bluetooth_version",
    "charging_interface",
    "compatibility",
    "switch_type",
    "brightness",
    "colour_temperature",
    "microphone_performance",
    "comfort_measurements",
    "sound_quality_measurements",
    "latency_measurements",
    "noise_performance_measurements",
]


class ComparisonPreference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["lower_price", "lighter_weight", "longer_battery", "noise_cancelling"]
    against_product_id: UUID | None = Field(
        default=None,
        description="Required for numeric preferences; another ID in this group. "
        "For noise_cancelling omit it: sourced True is required instead.",
    )


class ComparisonItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    product_id: UUID
    reason: str = Field(
        min_length=1,
        max_length=800,
        description=(
            "Explain this product alone from cited public facts and the current purpose. "
            "Use structured fields for other products, differences and unknown specifications."
        ),
    )
    fact_refs: tuple[FactReference, ...] = Field(min_length=1, max_length=12)
    preferences: tuple[ComparisonPreference, ...] = Field(default=(), max_length=4)

    @model_validator(mode="after")
    def meaningful_reason(self) -> Self:
        if not self.reason.strip():
            raise ValueError("A comparison reason cannot be whitespace")
        return self


class ComparisonDifference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    field: DifferenceField
    left_product_id: UUID
    right_product_id: UUID


class ComparisonUnknown(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    field: UnknownComparisonField
    product_ids: tuple[UUID, ...] = Field(min_length=1, max_length=10)


class ComparisonGroup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tool_call_id: str = Field(min_length=1, max_length=128)
    items: tuple[ComparisonItem, ...] = Field(min_length=2, max_length=10)
    differences: tuple[ComparisonDifference, ...] = Field(default=(), max_length=20)
    unknowns: tuple[ComparisonUnknown, ...] = Field(default=(), max_length=20)


class ComparisonExplanation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    groups: tuple[ComparisonGroup, ...] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def bounded_distinct_groups(self) -> Self:
        if len({g.tool_call_id for g in self.groups}) != len(self.groups):
            raise ValueError("Comparison groups must have distinct source calls")
        if sum(len(g.items) for g in self.groups) > 20:
            raise ValueError("At most twenty comparison item occurrences may be displayed")
        return self
