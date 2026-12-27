from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.interaction import (
    WorkflowAction,
    WorkflowPlan,
    WorkflowProposal,
    WorkflowStep,
)


def test_unverified_proposal_cannot_become_a_workflow_link() -> None:
    from ecommerce_agent.commerce.agent_workflows import project_workflow

    proposal = WorkflowProposal(kind="catalog", proposal_id=uuid4())
    plan = WorkflowPlan(
        id=uuid4(),
        title="发布商品",
        steps=(
            WorkflowStep(
                id="publish",
                kind="catalog_change",
                title="发布",
                status="completed",
                proposal=proposal,
                action=WorkflowAction(
                    kind="proposal", target="catalog", entity_id=proposal.proposal_id
                ),
            ),
        ),
    )
    result = project_workflow(plan, {})
    assert result.steps[0].status == "needs_input"
    assert result.steps[0].proposal is None
    assert result.steps[0].action is None
    assert "已发布" not in (result.steps[0].detail or "")


@pytest.mark.parametrize(
    "job_status,expected",
    [
        (None, "running"),
        ("queued", "running"),
        ("running", "running"),
        ("succeeded", "completed"),
        ("failed", "failed"),
        ("cancelled", "cancelled"),
    ],
)
def test_image_completion_comes_from_the_job(job_status: str | None, expected: str) -> None:
    from ecommerce_agent.commerce.agent_workflows import WorkflowEvidence, project_workflow

    proposal_id = uuid4()
    plan = WorkflowPlan(
        id=uuid4(),
        title="生成图片",
        steps=(
            WorkflowStep(
                id="image",
                kind="image_task",
                title="生成图片",
                status="completed",
            ),
        ),
    )
    result = project_workflow(
        plan,
        {
            "image": WorkflowEvidence(
                proposal=WorkflowProposal(kind="image", proposal_id=proposal_id),
                proposal_status="accepted",
                job_status=job_status,
            )
        },
    )
    assert result.steps[0].status == expected
    assert result.status == expected


def test_applied_draft_does_not_complete_a_publish_goal() -> None:
    from ecommerce_agent.commerce.agent_workflows import WorkflowEvidence, project_workflow

    plan = WorkflowPlan(
        id=uuid4(),
        title="上架新品",
        steps=(
            WorkflowStep(
                id="publish",
                kind="catalog_change",
                title="上架新品",
                operation="publish",
            ),
        ),
    )
    result = project_workflow(
        plan,
        {
            "publish": WorkflowEvidence(
                proposal=WorkflowProposal(kind="catalog", proposal_id=uuid4()),
                proposal_status="applied",
                operation="create",
                published=False,
            )
        },
    )
    assert result.steps[0].status == "needs_input"
    assert "草稿" in (result.steps[0].detail or "")
    assert result.steps[0].action is not None
    assert result.steps[0].action.kind == "proposal"


@pytest.mark.parametrize(
    "state,expected",
    [
        ("queued", "running"),
        ("processing", "running"),
        ("review", "needs_confirmation"),
        ("succeeded", "completed"),
    ],
)
def test_refund_success_requires_the_actual_refund_state(state: str, expected: str) -> None:
    from ecommerce_agent.commerce.agent_workflows import WorkflowEvidence, project_workflow

    case_id = uuid4()
    plan = WorkflowPlan(
        id=uuid4(),
        title="恢复退款",
        task_mode="merchant_ops",
        steps=(WorkflowStep(id="refund", kind="refund_recovery", title="恢复退款"),),
    )
    result = project_workflow(
        plan,
        {
            "refund": WorkflowEvidence(
                refund_state=state,
                case_status="refund_queued",
                case_id=case_id,
            )
        },
    )
    assert result.steps[0].status == expected
    if state == "review":
        assert result.steps[0].action == WorkflowAction(
            kind="aftersale",
            target="merchant-aftersales",
            entity_id=case_id,
        )
    if state != "succeeded":
        assert "已退款" not in (result.steps[0].detail or "")


def test_confirmed_aftersale_application_does_not_claim_refund_success() -> None:
    from ecommerce_agent.commerce.agent_workflows import WorkflowEvidence, project_workflow

    plan = WorkflowPlan(
        id=uuid4(),
        title="售后",
        steps=(
            WorkflowStep(
                id="apply",
                kind="aftersale_request",
                title="准备售后",
            ),
        ),
    )
    result = project_workflow(
        plan,
        {
            "apply": WorkflowEvidence(
                proposal=WorkflowProposal(kind="aftersale", proposal_id=uuid4()),
                proposal_status="confirmed",
                case_status="requested",
                case_id=uuid4(),
            )
        },
    )
    assert result.steps[0].status == "completed"
    assert "申请" in (result.steps[0].detail or "")
    assert "已退款" not in (result.steps[0].detail or "")


def test_read_steps_allow_original_goal_resume_but_completed_steps_do_not() -> None:
    from ecommerce_agent.commerce.agent_workflows import project_workflow

    plan = WorkflowPlan(
        id=uuid4(),
        title="比较商品",
        steps=(
            WorkflowStep(id="search", kind="search", title="查找", status="completed"),
            WorkflowStep(id="compare", kind="compare", title="比较", status="needs_input"),
        ),
    )
    result = project_workflow(plan, {})
    assert result.steps[0].action is None
    assert result.steps[1].action == WorkflowAction(
        kind="resume",
        target="workflow",
        entity_id=plan.id,
    )


def test_missing_write_conditions_can_resume_original_goal_and_cancellation_is_preserved() -> None:
    from ecommerce_agent.commerce.agent_workflows import project_workflow

    plan = WorkflowPlan(
        id=uuid4(),
        title="商品任务",
        steps=(
            WorkflowStep(id="draft", kind="catalog_change", title="准备草稿", status="needs_input"),
            WorkflowStep(id="image", kind="image_task", title="生成图片", status="cancelled"),
        ),
    )
    result = project_workflow(plan, {})
    assert result.steps[0].action == WorkflowAction(
        kind="resume",
        target="workflow",
        entity_id=plan.id,
    )
    assert result.steps[1].status == "cancelled" and result.steps[1].action is None


def test_customer_refund_lookup_is_visible_without_merchant_membership() -> None:
    from ecommerce_agent.commerce.agent_workflows import merchant_access_allowed

    plan = WorkflowPlan(
        id=uuid4(),
        title="查询我的退款",
        task_mode="aftersales",
        steps=(WorkflowStep(id="refund", kind="refund_lookup", title="查询退款"),),
    )
    assert merchant_access_allowed(plan, None)
    managed = plan.model_copy(
        update={
            "steps": (
                plan.steps[0].model_copy(
                    update={
                        "operation": "managed_refund",
                    }
                ),
            )
        }
    )
    assert not merchant_access_allowed(managed, None)
    assert not merchant_access_allowed(managed, "catalog_editor")
    assert merchant_access_allowed(managed, "catalog_manager")


@pytest.mark.parametrize("state,expected", [("creating", "running"), ("paid", "completed")])
def test_purchase_progress_uses_order_payment_facts_without_repeat_resume(
    state: str, expected: str
) -> None:
    from ecommerce_agent.agent.models.interaction import UiEntity
    from ecommerce_agent.commerce.agent_workflows import WorkflowEvidence, project_workflow

    plan = WorkflowPlan(
        id=uuid4(),
        title="购买商品",
        task_mode="shopping",
        steps=(
            WorkflowStep(
                id="buy",
                kind="cart_change",
                title="购买",
                operation="purchase",
                target=UiEntity(kind="order", id=uuid4()),
            ),
        ),
    )
    result = project_workflow(
        plan,
        {
            "buy": WorkflowEvidence(
                order_status="paid" if state == "paid" else "pending_payment",
                payment_state=state,
                has_order_receipt=True,
            )
        },
    )
    assert result.status == expected
    assert result.steps[0].action is not None
    assert result.steps[0].action.kind == "navigate"
    assert result.steps[0].action.target == "purchases"
