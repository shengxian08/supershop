"""Provider-neutral identifiers only; a reference never grants resource access."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from ecommerce_agent.agent.models.dialogue import QuestionField, TurnIntent
from ecommerce_agent.agent.models.tasks import TaskMode

type ConstraintValue = (
    StrictStr
    | StrictInt
    | StrictBool
    | Annotated[
        tuple[Annotated[StrictStr, Field(min_length=1, max_length=50)], ...], Field(max_length=10)
    ]
)


class SessionReferences(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    product_ids: tuple[UUID, ...] = Field(default=(), max_length=8)
    candidate_product_ids: tuple[UUID, ...] = Field(
        default=(), max_length=20, exclude_if=lambda value: not value
    )
    recommendation_source_run_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    displayed_recommendation_source_run_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    recommendation_count_mode: Literal["default", "specified", "unlimited"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    requested_recommendation_count: Annotated[StrictInt, Field(ge=1, le=20)] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    selected_product_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    focused_product_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    recommended_product_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    selected_order_no: str | None = Field(
        default=None, max_length=64, exclude_if=lambda value: value is None
    )
    last_turn_intent: TurnIntent | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    preference_fields: tuple[Literal["use_case"], ...] = Field(
        default=(), max_length=1, exclude_if=lambda value: not value
    )
    pending_question: QuestionField | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    candidates_truncated: bool = Field(
        default=False, strict=True, exclude_if=lambda value: not value
    )
    order_numbers: tuple[Annotated[str, Field(min_length=1, max_length=64)], ...] = Field(
        default=(), max_length=8
    )
    selected_task: TaskMode | None = Field(default=None, exclude_if=lambda value: value is None)
    selected_constraints: dict[str, ConstraintValue] | None = Field(
        default=None,
        max_length=24,
        exclude_if=lambda value: value is None,
    )
    products_truncated: bool = Field(default=False, strict=True)
    orders_truncated: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def bounded_identifiers(self) -> "SessionReferences":
        if (self.recommendation_count_mode == "specified") != (
            self.requested_recommendation_count is not None
        ):
            raise ValueError("Only specified recommendation count mode requires a count")
        if (
            (
                self.selected_constraints is not None
                and any(
                    len(v) > 128 if isinstance(v, str) else False
                    for v in self.selected_constraints.values()
                )
            )
            or len(set(self.product_ids)) != len(self.product_ids)
            or len(set(self.candidate_product_ids)) != len(self.candidate_product_ids)
            or (
                self.selected_product_id is not None
                and self.selected_product_id not in (*self.product_ids, *self.candidate_product_ids)
            )
            or (
                self.focused_product_id is not None
                and self.focused_product_id not in (*self.product_ids, *self.candidate_product_ids)
            )
            or len(set(self.order_numbers)) != len(self.order_numbers)
            or any(not number.strip() for number in self.order_numbers)
            or len(self.model_dump_json().encode("utf-8")) > 4096
        ):
            raise ValueError("Invalid bounded session references")
        return self


EMPTY_REFERENCES = SessionReferences()
