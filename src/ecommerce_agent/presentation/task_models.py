"""Versioned, durable task outcome; free text and model constraints remain unverified."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictInt,
    ValidationError,
    model_validator,
)

from ecommerce_agent.agent.models.comparisons import ComparisonExplanation
from ecommerce_agent.agent.models.dialogue import QuestionField, Recommendation, TurnIntent
from ecommerce_agent.agent.models.tasks import TaskMode


class TaskFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tool_call_id: str = Field(max_length=128)
    tool_name: str = Field(max_length=64)
    path: str = Field(max_length=160)
    value: JsonValue
    observed_at: str | None = None
    label: str | None = Field(default=None, max_length=100)
    display_value: str | None = Field(default=None, max_length=1200)
    subject: str | None = Field(default=None, max_length=200)
    product_id: UUID | None = None


class RemovedRecommendationEvidence(BaseModel):
    """One removed choice and its server-verified facts, within the operation's source."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    recommendation: Recommendation
    facts: tuple[TaskFact, ...] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def bound_facts(self) -> "RemovedRecommendationEvidence":
        refs = {(r.tool_call_id, r.path.removeprefix('output.'))
                for r in self.recommendation.fact_refs}
        facts = {(fact.tool_call_id, fact.path) for fact in self.facts}
        if (not refs or not refs.issubset(facts)
                or any(f.product_id != self.recommendation.product_id for f in self.facts)
                or len({f.subject for f in self.facts if f.subject}) != 1):
            raise ValueError("Removed evidence must resolve the removed choice's own facts")
        return self


class RecommendationOperation(BaseModel):
    """Bounded server provenance, created only after a checked local replacement."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["replace_one"] = "replace_one"
    source_run_id: UUID
    result_run_id: UUID
    target_position: Annotated[StrictInt, Field(ge=1, le=20)]
    before_product_ids: tuple[UUID, ...] = Field(min_length=1, max_length=20)
    after_product_ids: tuple[UUID, ...] = Field(min_length=1, max_length=20)
    removed_evidence: RemovedRecommendationEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def consistent_replacement(self) -> "RecommendationOperation":
        old, new, index = self.before_product_ids, self.after_product_ids, self.target_position - 1
        if (self.source_run_id == self.result_run_id or len(old) != len(new)
                or len(set(old)) != len(old) or len(set(new)) != len(new)
                or index >= len(old) or new[index] in old
                or any(new[i] != identity for i, identity in enumerate(old) if i != index)):
            raise ValueError("Operation must prove exactly one changed position in distinct runs")
        if (self.removed_evidence is not None
                and self.removed_evidence.recommendation.product_id != old[index]):
            raise ValueError("Removed evidence must bind the changed position before replacement")
        return self


class TaskOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    task_mode: TaskMode
    outcome: Literal["verified", "needs_input", "needs_confirmation", "unknown", "failed"]
    facts: tuple[TaskFact, ...] = Field(default=(), max_length=40)
    constraints: dict[str, JsonValue] = Field(default_factory=dict)
    constraint_origin: Literal["model_interpretation"] = "model_interpretation"
    free_text_support: Literal["unverified"] = "unverified"
    draft: str | None = Field(default=None, max_length=4000)
    issues: tuple[str, ...] = Field(default=(), max_length=20)
    subtasks: tuple[str, ...] = Field(default=(), max_length=4)
    summary: str | None = Field(default=None, max_length=1000)
    clarification_fields: tuple[str, ...] = Field(default=(), max_length=8)
    intent: TurnIntent | None = None
    answer_scope: Literal['recommendations', 'constraints'] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    recommended_product_id: UUID | None = None
    recommendations: tuple[Recommendation, ...] = Field(default=(), max_length=20)
    comparison_details: ComparisonExplanation | None = None
    recommendation_source_run_id: UUID | None = None
    recommendation_operation: RecommendationOperation | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    recommendation_count_mode: Literal["default", "specified", "unlimited"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    requested_recommendation_count: Annotated[StrictInt, Field(ge=1, le=20)] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    selected_product_id: UUID | None = None
    selected_order_no: str | None = Field(default=None, max_length=64)
    recommendation_reasons: tuple[str, ...] = Field(default=(), max_length=8)
    assumptions: dict[str, str] = Field(default_factory=dict, max_length=4)
    preference_fields: tuple[Literal["use_case"], ...] = Field(default=(), max_length=1)
    next_question: QuestionField | None = None
    answer_origin: Literal["legacy", "grounded", "fallback"] = "legacy"

    @model_validator(mode="after")
    def consistent_recommendation_count(self) -> "TaskOutcome":
        if (self.recommendation_count_mode == "specified") != (
            self.requested_recommendation_count is not None
        ):
            raise ValueError("Only specified recommendation count mode requires a count")
        operation = self.recommendation_operation
        if operation is not None and (
            self.task_mode != "shopping" or self.outcome != "verified"
            or operation.result_run_id != self.recommendation_source_run_id
            or operation.after_product_ids
            != tuple(item.product_id for item in self.recommendations)
            or self.intent not in {"revise_recommendation", "explain_recommendation"}
        ):
            raise ValueError("Operation must bind this verified recommendation source and order")
        return self

    def verified_operation(self) -> RecommendationOperation | None:
        """Recheck copied or stale provenance before it is used as historical evidence."""
        operation = self.recommendation_operation
        if operation is None or self.outcome != 'verified':
            return None
        try:
            operation = RecommendationOperation.model_validate(operation.model_dump(mode='json'))
        except ValidationError:
            return None
        if (operation.result_run_id != self.recommendation_source_run_id
                or operation.after_product_ids
                != tuple(r.product_id for r in self.recommendations)):
            return None
        return operation


class TaskOutcomeBlock(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["agent_task"] = "agent_task"
    data: TaskOutcome
