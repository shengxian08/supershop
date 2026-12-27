"""A purchase receipt completes only the lookup of that same order."""

from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.interaction import (
    UiEntity,
    WorkflowPlan,
    WorkflowStatus,
    WorkflowStep,
)
from ecommerce_agent.commerce.agent_workflows import WorkflowEvidence, project_workflow


def purchase_plan(
    *, target: UiEntity | None = None, status: WorkflowStatus = "pending"
) -> tuple[WorkflowPlan, WorkflowEvidence]:
    order = UiEntity(kind="order", id=uuid4())
    plan = WorkflowPlan(
        id=uuid4(),
        title="Purchase and verify",
        steps=(
            WorkflowStep(
                id="buy", kind="cart_change", title="Buy", operation="purchase", target=order
            ),
            WorkflowStep(id="detail", kind="product_detail", title="Details", status="completed"),
            WorkflowStep(
                id="lookup", kind="order_lookup", title="Order", status=status, target=target
            ),
        ),
    )
    fact = WorkflowEvidence(
        order_id=order.id, order_status="paid", payment_state="paid", has_order_receipt=True
    )
    return plan, fact


def test_purchase_only_legacy_followup_is_bound_to_verified_order_without_changing_history() -> (
    None
):
    plan, fact = purchase_plan()
    result = project_workflow(plan, {"buy": fact}, purchase_only=True)
    assert result.status == "completed"
    assert result.steps[2].target == plan.steps[0].target
    assert result.steps[2].action is not None
    assert result.steps[2].action.entity_id == fact.order_id
    assert result.steps[2].action.target == "purchases"
    assert plan.steps[2].target is None and plan.steps[2].status == "pending"
    assert result.summary is not None and "3/3" in result.summary


@pytest.mark.parametrize("status", ["pending_payment", "paid", "cancelled", "refunded"])
def test_read_completion_is_separate_from_payment_completion(status: str) -> None:
    plan, fact = purchase_plan()
    fact = WorkflowEvidence(order_id=fact.order_id, order_status=status, has_order_receipt=True)
    result = project_workflow(plan, {"buy": fact}, purchase_only=True)
    assert result.steps[2].status == "completed"
    assert result.steps[0].status != "completed"


def test_explicit_same_order_lookup_uses_its_own_verified_receipt() -> None:
    plan, fact = purchase_plan()
    lookup = plan.steps[2].model_copy(update={"target": plan.steps[0].target})
    plan = plan.model_copy(update={"steps": (*plan.steps[:2], lookup)})
    assert project_workflow(plan, {"lookup": fact}).steps[2].status == "completed"


@pytest.mark.parametrize(
    "reason",
    [
        "mixed_request",
        "cancelled",
        "missing",
        "choice",
        "other_order",
        "other_kind",
        "no_receipt",
        "wrong_receipt",
        "unknown_status",
        "two_orders",
        "unresolved_second_purchase",
    ],
)
def test_ambiguous_or_unverified_lookup_is_not_completed(reason: str) -> None:
    plan, fact = purchase_plan()
    evidence = {"buy": fact}
    lookup = plan.steps[2]
    if reason == "cancelled":
        lookup = lookup.model_copy(update={"status": "cancelled"})
    elif reason == "missing":
        lookup = lookup.model_copy(update={"missing_fields": ("order",)})
    elif reason == "other_order":
        lookup = lookup.model_copy(update={"target": UiEntity(kind="order", id=uuid4())})
    elif reason == "other_kind":
        assert fact.order_id is not None
        lookup = lookup.model_copy(update={"target": UiEntity(kind="product", id=fact.order_id)})
    elif reason == "no_receipt":
        evidence["buy"] = WorkflowEvidence(order_id=fact.order_id, order_status="paid")
    elif reason == "wrong_receipt":
        evidence["buy"] = WorkflowEvidence(
            order_id=uuid4(), order_status="paid", has_order_receipt=True
        )
    elif reason == "unknown_status":
        evidence["buy"] = WorkflowEvidence(
            order_id=fact.order_id, order_status="made_up", has_order_receipt=True
        )
    plan = plan.model_copy(update={"steps": (*plan.steps[:2], lookup)})
    if reason == "choice":
        plan = plan.model_copy(update={"choices": (UiEntity(kind="order", id=uuid4()),)})
    if reason in {"two_orders", "unresolved_second_purchase"}:
        other = UiEntity(kind="order", id=uuid4())
        plan = plan.model_copy(
            update={
                "steps": (
                    *plan.steps,
                    plan.steps[0].model_copy(update={"id": "buy2", "target": other}),
                )
            }
        )
        if reason == "two_orders":
            evidence["buy2"] = WorkflowEvidence(
                order_id=other.id, order_status="paid", has_order_receipt=True
            )
    result = project_workflow(plan, evidence, purchase_only=reason != "mixed_request")
    assert result.steps[2].status == lookup.status
    assert result.steps[2].target == lookup.target
