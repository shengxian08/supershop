# ruff: noqa: RUF001
from uuid import UUID, uuid4

import pytest

from ecommerce_agent.agent.models.interaction import UiContext, UiEntity
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolError, ToolFailure, ToolSuccess


@pytest.mark.parametrize(
    "message",
    [
        "帮我看看这单能不能退款，先别申请",
        "如果要退款应该怎么做？",
        "请问退款一般怎么申请？",
        "先比较这两件，不要加入购物车",
        "别改价格，我只是问能不能降价",
        "不要发货，查一下物流",
        "只咨询一下上架流程",
        "帮我看看怎么修改商品",
        "Can you explain how to return this?",
    ],
)
def test_consultation_never_authorizes_a_mutation(message: str) -> None:
    decision = InteractionDecision(message, "aftersales", SessionReferences())
    assert not decision.mutations


def test_negation_is_scoped_to_the_operation_and_last_correction_wins() -> None:
    decision = InteractionDecision(
        "别下单，把这件加入购物车；不，先别加购，比较一下", "shopping", SessionReferences()
    )
    assert "propose_cart_change" not in decision.mutations
    assert "portfolio_buy_now" not in decision.mutations
    plan = decision.plan(uuid4())
    assert plan is not None
    assert "compare" in {step.kind for step in plan.steps}


def test_one_utterance_preserves_both_business_goals() -> None:
    decision = InteractionDecision(
        "先查这笔退款进度，再把这件商品价格改为99元，准备修改提案",
        "merchant_ops",
        SessionReferences(),
    )
    plan = decision.plan(uuid4())
    assert plan is not None
    assert [step.kind for step in plan.steps] == ["refund_lookup", "catalog_change"]
    assert "propose_catalog_change" in decision.mutations
    assert "propose_order_dispatch" not in decision.mutations


def test_current_selection_precedes_history_and_explicit_text_precedes_selection() -> None:
    old, selected, explicit = uuid4(), uuid4(), uuid4()
    refs = SessionReferences(product_ids=(old,), selected_product_id=old)
    context = UiContext(page="shop", selection=(UiEntity(kind="product", id=selected),))
    decision = InteractionDecision("看看这件的详情", "shopping", refs, ui_context=context)
    target = decision.target("product")
    assert target is not None and target.id == selected
    decision = InteractionDecision(
        f"看看商品 {explicit} 的详情", "shopping", refs, ui_context=context
    )
    target = decision.target("product")
    assert target is not None and target.id == explicit
    prepared = decision.prepare(
        ToolCallRequest(
            tool_call_id="detail",
            name="get_product_detail",
            arguments={"product_id": str(selected)},
        )
    )
    assert prepared.arguments["product_id"] == str(explicit)


def test_ordinal_binds_to_displayed_order_and_does_not_guess_truncated_lists() -> None:
    products = tuple(UiEntity(kind="product", id=uuid4()) for _ in range(3))
    context = UiContext(page="shop", candidates=products)
    decision = InteractionDecision(
        "选第二件，看看详情", "shopping", SessionReferences(), ui_context=context
    )
    assert decision.target("product") == products[1]
    incomplete = context.model_copy(update={"truncated": True})
    decision = InteractionDecision(
        "把第二件加入购物车", "shopping", SessionReferences(), ui_context=incomplete
    )
    with pytest.raises(ValueError, match="选择"):
        decision.prepare(
            ToolCallRequest(
                tool_call_id="cart",
                name="propose_cart_change",
                arguments={"product_id": str(products[0].id), "quantity": 1},
            )
        )
    plan = decision.plan(uuid4())
    assert plan is not None and plan.choices == products


def test_successful_proposal_remains_confirmation_and_failure_does_not_erase_it() -> None:
    decision = InteractionDecision(
        "将这件加入购物车，再比较这两件", "shopping", SessionReferences()
    )
    proposal = uuid4()
    result = ToolSuccess(
        tool_call_id="cart",
        tool_name="propose_cart_change",
        output={
            "proposal_id": str(proposal),
            "status": "pending",
            "requires_explicit_confirmation": True,
        },
    )
    plan = decision.plan(uuid4(), observations=(result,), failed=True)
    assert plan is not None
    cart = next(step for step in plan.steps if step.kind == "cart_change")
    assert cart.status == "needs_confirmation"
    assert cart.proposal is not None and cart.proposal.proposal_id == proposal
    assert next(step for step in plan.steps if step.kind == "compare").status == "failed"


def test_model_statement_cannot_complete_without_business_evidence() -> None:
    decision = InteractionDecision("帮我准备发货提案", "merchant_ops", SessionReferences())
    plan = decision.plan(uuid4(), answer='{"outcome":"answer","content":"已经发货成功"}')
    assert plan is not None
    assert plan.status == "needs_input"
    assert plan.steps[0].status != "completed"
    assert "tracking_number" in plan.steps[0].missing_fields


def test_resume_preserves_operation_and_existing_confirmation_without_recreating() -> None:
    decision = InteractionDecision("把这件加入购物车", "shopping", SessionReferences())
    proposal = uuid4()
    original_id = uuid4()
    existing = decision.plan(
        original_id,
        observations=(
            ToolSuccess(
                tool_call_id="c",
                tool_name="propose_cart_change",
                output={"proposal_id": str(proposal), "status": "pending"},
            ),
        ),
    )
    resume = InteractionDecision("继续", "shopping", SessionReferences(), workflow=existing)
    assert "propose_cart_change" not in resume.mutations
    plan = resume.plan(uuid4())
    assert plan is not None
    assert plan.id == original_id
    assert plan.steps[0].proposal is not None and plan.steps[0].proposal.proposal_id == proposal


def test_failed_read_is_never_a_completed_goal() -> None:
    decision = InteractionDecision("看看这单物流", "aftersales", SessionReferences())
    failure = ToolFailure(
        tool_call_id="x",
        tool_name="get_order_status",
        error=ToolError(code="PURCHASE_NOT_FOUND", message="Not found"),
    )
    plan = decision.plan(UUID(int=1), observations=(failure,))
    assert plan is not None
    assert plan.steps[0].status == "needs_input"
    assert plan.status != "completed"
