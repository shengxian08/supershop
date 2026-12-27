# ruff: noqa: RUF001
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.models.interaction import UiContext, UiEntity, WorkflowPlan
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.commerce.dispatch_proposals import dispatch_batch_request_id
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolSuccess,
    to_json_object,
    to_json_value,
)


def dispatch_proposal(plan: Any, order_id: UUID, proposal_id: UUID) -> dict[str, Any]:
    return {
        "proposal_id": str(proposal_id),
        "client_request_id": str(
            dispatch_batch_request_id(plan.id, order_id, plan.dispatch_context.revision)
        ),
        "digest": "a" * 64,
        "input": {
            "order_id": str(order_id),
            "carrier": "作品集模拟承运商",
            "tracking_number": "SYNTH-" + proposal_id.hex.upper(),
        },
        "order": {
            "order_id": str(order_id),
            "order_no": "SYNTH-TEST-1",
            "status": "paid",
            "currency": "CNY",
            "total_amount_minor": 100,
            "items": [],
            "created_at": "2026-10-25T00:00:00Z",
        },
        "status": "pending",
        "created_at": "2026-10-25T00:00:00Z",
        "expires_at": "2026-10-26T00:00:00Z",
        "finished_at": None,
        "result": None,
    }


def workflow(*, carrier: str | None = "作品集模拟承运商", count: int = 4) -> Any:
    return WorkflowPlan.model_validate(
        {
            "id": str(uuid4()),
            "title": "准备订单发货",
            "task_mode": "merchant_ops",
            "status": "needs_input",
            "steps": [{"id": "dispatch", "kind": "dispatch", "title": "准备订单发货"}],
            "dispatch_context": {
                "version": 1,
                "revision": 1,
                "carrier": carrier,
                "tracking_mode": "synthetic_auto",
                "candidate_snapshot_id": str(uuid4()),
                "candidates": [
                    {"order_id": str(uuid4()), "order_no": f"SYNTH-TEST-{i}", "ordinal": i}
                    for i in range(1, count + 1)
                ],
                "has_more": True,
                "next_cursor": "next-fixture",
                "selected_order_ids": [],
            },
        }
    )


def checked_plan(decision: InteractionDecision, **kwargs: Any) -> Any:
    result = decision.plan(uuid4(), **kwargs)
    assert result is not None and result.dispatch_context is not None
    return result


def test_dispatch_contract_roundtrips_and_omits_absent_optional_fields() -> None:
    plan = workflow()
    assert plan.model_dump(mode="json")["dispatch_context"]["carrier"] == "作品集模拟承运商"
    old = WorkflowPlan(id=uuid4(), title="旧任务", steps=plan.steps)
    assert "dispatch_context" not in old.model_dump(mode="json")
    assert "dispatch_input" not in UiContext(page="merchant").model_dump(mode="json")


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"operation": "refresh_candidates"},
        {"candidate_snapshot_id": str(uuid4())},
        {"carrier": None, "candidate_snapshot_id": None},
        {"carrier": "顺丰"},
    ],
)
def test_dispatch_input_optional_values_roundtrip_as_omitted_wire_fields(
    payload: dict[str, object],
) -> None:
    context = UiContext.model_validate({"page": "agent", "dispatch_input": payload})
    assert context.dispatch_input is not None
    if payload.get("carrier") is None:
        assert context.dispatch_input.carrier is None
    if payload.get("candidate_snapshot_id") is None:
        assert context.dispatch_input.candidate_snapshot_id is None
    expected = {
        "operation": "prepare",
        **{key: value for key, value in payload.items() if value is not None},
    }
    snapshot = context.model_dump(mode="json")
    assert snapshot["dispatch_input"] == expected
    assert (
        UiContext.model_validate_json(context.model_dump_json()).model_dump(mode="json") == snapshot
    )


@pytest.mark.parametrize(
    "mutation",
    [
        {"revision": 0},
        {"candidates": [{"order_id": str(uuid4()), "order_no": "BAD", "ordinal": 2}]},
        {"selected_order_ids": [str(uuid4())] * 9},
    ],
)
def test_invalid_server_dispatch_context_is_rejected(mutation: Any) -> None:
    payload = workflow().model_dump(mode="json")
    payload["dispatch_context"].update(mutation)
    with pytest.raises(ValidationError):
        WorkflowPlan.model_validate(payload)


def test_transcript_resume_supplement_preserves_carrier_and_selects_shown_fourth() -> None:
    plan = workflow()
    reply = f"继续处理原任务：{plan.title}。本次选择：待发货订单。本次补充：选择第4笔"
    decision = InteractionDecision(
        reply,
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        workflow_goal="为待发货订单使用作品集模拟承运商和运单号 SYNTH-TRACK-2026 准备发货提案。",
        synthetic_dispatch=True,
    )
    result = checked_plan(decision)
    assert result is not None
    assert result.dispatch_context.carrier == "作品集模拟承运商"
    assert result.dispatch_context.revision == 1
    selected = plan.dispatch_context.candidates[3].order_id
    assert result.dispatch_context.selected_order_ids == (selected,)
    assert [step.kind for step in result.steps] == ["dispatch"]
    request = decision.prepare(
        ToolCallRequest(
            tool_call_id="batch",
            name="propose_order_dispatch_batch",
            arguments=to_json_object(
                {"order_ids": [str(uuid4())], "carrier": "wrong", "revision": 99}
            ),
        )
    )
    assert request.model_dump(mode="json")["arguments"] == {
        "order_ids": [str(selected)],
        "carrier": "作品集模拟承运商",
        "revision": 1,
    }


@pytest.mark.parametrize(
    "reply,positions",
    [
        ("4", [4]),
        ("选第4笔", [4]),
        ("1、3、4", [1, 3, 4]),
        ("选择1-4", [1, 2, 3, 4]),
        ("选择第1、3、4笔", [1, 3, 4]),
    ],
)
def test_selection_forms_use_persisted_candidate_order(reply: str, positions: list[int]) -> None:
    plan = workflow()
    decision = InteractionDecision(
        reply, "merchant_ops", SessionReferences(), workflow=plan, synthetic_dispatch=True
    )
    actual = checked_plan(decision)
    assert actual.dispatch_context.selected_order_ids == tuple(
        plan.dispatch_context.candidates[index - 1].order_id for index in positions
    )
    assert len(actual.steps) == len(positions)
    assert all(step.kind == "dispatch" for step in actual.steps)


def test_more_than_eight_selection_is_rejected_without_silent_truncation() -> None:
    decision = InteractionDecision(
        "选择1-9",
        "merchant_ops",
        SessionReferences(),
        workflow=workflow(count=20),
        synthetic_dispatch=True,
    )
    actual = checked_plan(decision)
    assert actual.dispatch_context.selected_order_ids == ()
    assert "8" in actual.clarification
    with pytest.raises(ValueError):
        decision.prepare(ToolCallRequest(tool_call_id="x", name="propose_order_dispatch_batch"))


def test_ui_requires_exact_snapshot_and_ignores_client_candidate_reordering() -> None:
    plan = workflow()
    candidates = plan.dispatch_context.candidates
    ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(plan.id),
            "selection": [{"kind": "order", "id": str(candidates[2].order_id)}],
            "candidates": [
                {"kind": "order", "id": str(item.order_id)} for item in reversed(candidates)
            ],
            "dispatch_input": {
                "candidate_snapshot_id": str(plan.dispatch_context.candidate_snapshot_id)
            },
        }
    )
    decision = InteractionDecision(
        "继续",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=ui,
        synthetic_dispatch=True,
    )
    assert checked_plan(decision).dispatch_context.selected_order_ids == (candidates[2].order_id,)
    assert ui.dispatch_input is not None
    stale = ui.model_copy(
        update={
            "dispatch_input": ui.dispatch_input.model_copy(
                update={"candidate_snapshot_id": uuid4()}
            )
        }
    )
    bad = InteractionDecision(
        "继续",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=stale,
        synthetic_dispatch=True,
    )
    assert "刷新" in checked_plan(bad).clarification
    with pytest.raises(ValueError):
        bad.prepare(ToolCallRequest(tool_call_id="x", name="propose_order_dispatch_batch"))


def test_carrier_amendment_retains_selection_and_increments_once() -> None:
    plan = workflow()
    selected = (plan.dispatch_context.candidates[0].order_id,)
    plan = plan.model_copy(
        update={
            "dispatch_context": plan.dispatch_context.model_copy(
                update={"selected_order_ids": selected}
            )
        }
    )
    decision = InteractionDecision(
        "承运商改为顺丰",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        synthetic_dispatch=True,
    )
    actual = checked_plan(decision)
    assert actual.dispatch_context.carrier == "顺丰"
    assert actual.dispatch_context.revision == 2
    assert actual.dispatch_context.selected_order_ids == selected
    assert checked_plan(decision).dispatch_context.revision == 2


def test_next_page_changes_only_snapshot_and_uses_owned_cursor() -> None:
    plan = workflow()
    ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(plan.id),
            "dispatch_input": {
                "candidate_snapshot_id": str(plan.dispatch_context.candidate_snapshot_id),
                "operation": "next_page",
            },
        }
    )
    decision = InteractionDecision(
        "下一页",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=ui,
        synthetic_dispatch=True,
    )
    request = decision.prepare(
        ToolCallRequest(
            tool_call_id="page",
            name="list_managed_orders",
            arguments=to_json_object({"cursor": "model-wrong"}),
        )
    )
    assert request.arguments == {"cursor": "next-fixture", "dispatchable_only": True}
    decision.record_request(request)
    observation = ToolSuccess(
        tool_call_id="page",
        tool_name="list_managed_orders",
        output=to_json_value(
            {
                "items": [{"order_id": str(uuid4()), "order_no": "PAGE2", "status": "paid"}],
                "has_more": False,
                "next_cursor": None,
            }
        ),
    )
    decision.activate((observation,))
    actual = checked_plan(decision, observations=(observation,))
    assert actual.dispatch_context.candidates[0].order_no == "PAGE2"
    assert (
        actual.dispatch_context.candidate_snapshot_id != plan.dispatch_context.candidate_snapshot_id
    )
    assert actual.dispatch_context.revision == 1


def test_explicit_public_number_requires_owned_merchant_lookup_and_advances() -> None:
    plan = workflow()
    decision = InteractionDecision(
        "订单号 NEW-ORDER-001",
        "aftersales",
        SessionReferences(),
        workflow=plan,
        synthetic_dispatch=True,
    )
    request = decision.prepare(
        ToolCallRequest(
            tool_call_id="lookup",
            name="get_managed_order",
            arguments=to_json_object({"order_id": str(uuid4())}),
        )
    )
    assert request.arguments == {"order_no": "NEW-ORDER-001"}
    decision.record_request(request)
    order_id = uuid4()
    observed = ToolSuccess(
        tool_call_id="lookup",
        tool_name="get_managed_order",
        output=to_json_value(
            {"order_id": str(order_id), "order_no": "NEW-ORDER-001", "status": "paid"}
        ),
    )
    decision.activate((observed,))
    prepared = decision.prepare(
        ToolCallRequest(tool_call_id="batch", name="propose_order_dispatch_batch")
    )
    assert prepared.arguments["order_ids"] == (str(order_id),)
    assert checked_plan(decision).task_mode == "merchant_ops"


def test_batch_proofs_project_one_step_per_order_without_claiming_shipped() -> None:
    plan = workflow()
    decision = InteractionDecision(
        "1、3、4", "merchant_ops", SessionReferences(), workflow=plan, synthetic_dispatch=True
    )
    request = decision.prepare(
        ToolCallRequest(tool_call_id="b", name="propose_order_dispatch_batch")
    )
    decision.record_request(request)
    proposals = [uuid4() for _ in range(3)]
    items = [
        {
            "order_id": str(order_id),
            "status": "prepared",
            "proposal": dispatch_proposal(plan, order_id, proposal),
            "error_code": None,
        }
        for order_id, proposal in zip(
            checked_plan(decision).dispatch_context.selected_order_ids, proposals, strict=True
        )
    ]
    observation = ToolSuccess(
        tool_call_id="b", tool_name=request.name, output=to_json_value({"items": items})
    )
    actual = checked_plan(decision, observations=(observation,))
    assert [step.proposal.proposal_id for step in actual.steps] == proposals
    assert all(step.status == "needs_confirmation" for step in actual.steps)


@pytest.mark.parametrize(
    "message", ["选择第4笔", "1、3、4", "1-4", "订单号 SYNTH-TEST-4", "承运商改为顺丰"]
)
def test_bounded_dispatch_followup_resumes_merchant_workflow(message: str) -> None:
    from ecommerce_agent.sessions.task_routing import continues_workflow

    assert continues_workflow(message, workflow())


@pytest.mark.parametrize(
    "message", ["查询我的订单物流", "推荐一把键盘", "重新开始购买耳机", "查询订单 OTHER-1 的物流"]
)
def test_independent_customer_query_does_not_resume_merchant_dispatch(message: str) -> None:
    from ecommerce_agent.sessions.task_routing import continues_workflow

    assert not continues_workflow(message, workflow())


@pytest.mark.parametrize(
    "damage", ["wrong_carrier", "duplicate_item", "wrong_request", "false_applied"]
)
def test_inconsistent_batch_result_never_creates_a_verified_workflow_proposal(damage: str) -> None:
    plan = workflow()
    decision = InteractionDecision(
        "1", "merchant_ops", SessionReferences(), workflow=plan, synthetic_dispatch=True
    )
    request = decision.prepare(
        ToolCallRequest(tool_call_id="b", name="propose_order_dispatch_batch")
    )
    decision.record_request(request)
    order_id = plan.dispatch_context.candidates[0].order_id
    proposal = dispatch_proposal(plan, order_id, uuid4())
    if damage == "wrong_carrier":
        proposal["input"]["carrier"] = "模型伪造"
    if damage == "wrong_request":
        proposal["client_request_id"] = str(uuid4())
    if damage == "false_applied":
        proposal["status"] = "applied"
    item = {
        "order_id": str(order_id),
        "status": "prepared",
        "error_code": None,
        "proposal": proposal,
    }
    observation = ToolSuccess(
        tool_call_id="b",
        tool_name=request.name,
        output=to_json_value({"items": [item, item] if damage == "duplicate_item" else [item]}),
    )
    result = checked_plan(decision, observations=(observation,))
    assert result.steps[0].proposal is None
    assert result.steps[0].status != "completed"


@pytest.mark.parametrize("ordinal", range(1, 21))
def test_each_page_position_is_stable_despite_merchant_ui_list_reordering(ordinal: int) -> None:
    plan = workflow(count=20)
    decision = InteractionDecision(
        f"第{ordinal}笔",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=UiContext(
            page="merchant",
            candidates=tuple(
                UiEntity(kind="order", id=candidate.order_id)
                for candidate in reversed(plan.dispatch_context.candidates)
            ),
        ),
        synthetic_dispatch=True,
    )
    assert checked_plan(decision).dispatch_context.selected_order_ids == (
        plan.dispatch_context.candidates[ordinal - 1].order_id,
    )


def test_legacy_without_trustworthy_candidate_mapping_asks_only_order_number() -> None:
    plan = workflow().model_copy(update={"dispatch_context": None})
    decision = InteractionDecision(
        "第4笔",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        workflow_goal="为待发货订单使用模拟承运商和运单号 SYNTH-TRACK-2026 准备发货提案。",
        synthetic_dispatch=True,
    )
    actual = checked_plan(decision)
    assert actual.dispatch_context.carrier == "模拟承运商"
    assert "订单号" in actual.clarification
    assert "承运商" not in actual.clarification and "运单号" not in actual.clarification


def test_carrier_amendment_preserves_original_non_dispatch_task_slots() -> None:
    from ecommerce_agent.agent.models.interaction import WorkflowStep

    plan = workflow()
    lookup = WorkflowStep(
        id="independent-read", kind="refund_lookup", title="原退款查询", status="completed"
    )
    plan = plan.model_copy(update={"steps": (lookup, *plan.steps)})
    decision = InteractionDecision(
        "1、3、4，承运商改为顺丰",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        synthetic_dispatch=True,
    )
    actual = checked_plan(decision)
    assert actual.steps[0] == lookup
    assert len(actual.steps) == 4
    assert actual.dispatch_context.carrier == "顺丰"


def test_reprepare_increments_revision_but_repeated_selection_does_not() -> None:
    plan = workflow()
    first = checked_plan(
        InteractionDecision(
            "1-4", "merchant_ops", SessionReferences(), workflow=plan, synthetic_dispatch=True
        )
    )
    repeated = checked_plan(
        InteractionDecision(
            "1-4", "merchant_ops", SessionReferences(), workflow=first, synthetic_dispatch=True
        )
    )
    assert first.dispatch_context.revision == repeated.dispatch_context.revision == 1
    prepared = checked_plan(
        InteractionDecision(
            "重新准备",
            "merchant_ops",
            SessionReferences(),
            workflow=repeated,
            synthetic_dispatch=True,
        )
    )
    assert prepared.dispatch_context.revision == 2
    assert prepared.dispatch_context.selected_order_ids == first.dispatch_context.selected_order_ids


def test_selection_that_exceeds_total_twelve_step_budget_is_not_silently_truncated() -> None:
    from ecommerce_agent.agent.models.interaction import WorkflowStep

    plan = workflow(count=20)
    plan = plan.model_copy(
        update={
            "steps": tuple(
                WorkflowStep(
                    id=f"read-{index}", kind="search", title="原独立目标", status="completed"
                )
                for index in range(5)
            )
            + plan.steps
        }
    )
    decision = InteractionDecision(
        "1-8", "merchant_ops", SessionReferences(), workflow=plan, synthetic_dispatch=True
    )
    result = checked_plan(decision)
    assert len(result.steps) <= 12
    assert result.dispatch_context.selected_order_ids == ()
    assert "12" in result.clarification


def test_workflow_shipped_claim_requires_real_dispatch_receipt_not_only_order_status() -> None:
    from ecommerce_agent.agent.models.interaction import WorkflowProposal, WorkflowStep
    from ecommerce_agent.commerce.agent_workflows import WorkflowEvidence, project_workflow

    step = WorkflowStep(
        id="dispatch",
        kind="dispatch",
        title="发货",
        proposal=WorkflowProposal(kind="dispatch", proposal_id=uuid4()),
    )
    plan = workflow().model_copy(update={"steps": (step,)})
    result = project_workflow(
        plan,
        {
            step.id: WorkflowEvidence(
                proposal=step.proposal, proposal_status="applied", order_status="shipped"
            )
        },
    )
    assert result.steps[0].status != "completed"


def test_trusted_capability_transition_accepts_old_visible_snapshot_then_binds_new_mode() -> None:
    plan = workflow()
    context = plan.dispatch_context.model_copy(update={"tracking_mode": "manual"})
    plan = plan.model_copy(update={"dispatch_context": context})
    ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(plan.id),
            "dispatch_input": {"candidate_snapshot_id": str(context.candidate_snapshot_id)},
        }
    )
    decision = InteractionDecision(
        "第4笔",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=ui,
        synthetic_dispatch=True,
    )
    actual = checked_plan(decision)
    assert actual.dispatch_context.tracking_mode == "synthetic_auto"
    assert actual.dispatch_context.candidate_snapshot_id != context.candidate_snapshot_id
    assert actual.dispatch_context.selected_order_ids == (context.candidates[3].order_id,)
    assert actual.dispatch_context.revision == 1


@pytest.mark.parametrize(
    "message",
    [
        "不要准备发货提案，只看看订单",
        "先不准备发货",
        "不要发货",
        "先别准备",
        "不要准备发货提案，只选第4笔看看",
        "只看看第4笔订单",
        "只读核对第4笔订单",
        "能不能准备第4笔发货提案",
        "如何给第4笔发货",
        "第4笔可以发货吗",
        "先看看订单",
    ],
)
@pytest.mark.parametrize("shape", ["raw", "frontend", "frontend_legacy_count"])
@pytest.mark.parametrize("retained_selection", [False, True])
def test_current_negative_consult_and_read_only_override_dispatch_continuation(
    message: str,
    shape: str,
    retained_selection: bool,
) -> None:
    plan = workflow()
    selected = plan.dispatch_context.candidates[3].order_id
    if retained_selection:
        plan = plan.model_copy(
            update={
                "dispatch_context": plan.dispatch_context.model_copy(
                    update={"selected_order_ids": (selected,)}
                )
            }
        )
    ui = None
    if shape != "raw":
        ui = UiContext.model_validate(
            {
                "page": "agent",
                "workflow_id": str(plan.id),
                "selection": [{"kind": "order", "id": str(selected)}],
                "dispatch_input": {
                    "candidate_snapshot_id": str(plan.dispatch_context.candidate_snapshot_id),
                    "operation": "prepare",
                },
            }
        )
        if shape == "frontend_legacy_count":
            message += "；为选中的 1 笔订单准备发货提案"
        message = f"继续处理原任务：{plan.title}\n本次补充：{message}"
    decision = InteractionDecision(
        message,
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        workflow_goal="为待发货订单使用作品集模拟承运商准备发货提案。",
        ui_context=ui,
        synthetic_dispatch=True,
    )
    assert "propose_order_dispatch_batch" not in decision.mutations
    assert "propose_order_dispatch_batch" not in decision.activate(())
    assert decision.dispatch is not None and not decision.dispatch.can_prepare
    with pytest.raises(ValueError):
        decision.prepare(
            ToolCallRequest(tool_call_id="denied", name="propose_order_dispatch_batch")
        )
    actual = checked_plan(decision)
    assert actual.dispatch_context.carrier == "作品集模拟承运商"
    assert actual.dispatch_context.revision == 1
    assert all(step.proposal is None for step in actual.steps)


@pytest.mark.parametrize(
    "message",
    [
        "第4笔",
        "1、3、4",
        "承运商改为顺丰",
        "重新准备",
        "只准备提案，不要实际发货",
        "只准备发货提案，不要直接登记发货",
        "不要实际发货，只准备提案",
        "只准备提案，不要发货",
    ],
)
def test_actual_dispatch_continuation_and_preparation_only_requests_remain_authorized(
    message: str,
) -> None:
    plan = workflow()
    plan = plan.model_copy(
        update={
            "dispatch_context": plan.dispatch_context.model_copy(
                update={"selected_order_ids": (plan.dispatch_context.candidates[3].order_id,)}
            )
        }
    )
    decision = InteractionDecision(
        message, "merchant_ops", SessionReferences(), workflow=plan, synthetic_dispatch=True
    )
    assert decision.dispatch is not None and decision.dispatch.can_prepare
    assert "propose_order_dispatch_batch" in decision.activate(())
    assert decision.prepare(
        ToolCallRequest(tool_call_id="allowed", name="propose_order_dispatch_batch")
    )


@pytest.mark.parametrize(
    "selection_case", ["retained_and_current", "nonretained", "stale_snapshot"]
)
def test_cross_page_selection_only_accepts_trusted_retained_ids_and_current_page(
    selection_case: str,
) -> None:
    from ecommerce_agent.agent.models.interaction import DispatchCandidate

    plan = workflow(count=1)
    prior_id = plan.dispatch_context.candidates[0].order_id
    current_id = uuid4()
    context = plan.dispatch_context.model_copy(
        update={
            "candidate_snapshot_id": uuid4(),
            "has_more": False,
            "next_cursor": None,
            "candidates": (DispatchCandidate(order_id=current_id, order_no="PAGE-2", ordinal=1),),
            "selected_order_ids": (prior_id,),
        }
    )
    plan = plan.model_copy(update={"dispatch_context": context})
    ids = (prior_id, current_id) if selection_case != "nonretained" else (prior_id, uuid4())
    snapshot = context.candidate_snapshot_id if selection_case != "stale_snapshot" else uuid4()
    ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(plan.id),
            "selection": [{"kind": "order", "id": str(identifier)} for identifier in ids],
            "dispatch_input": {"candidate_snapshot_id": str(snapshot), "operation": "prepare"},
        }
    )
    decision = InteractionDecision(
        "为选中的 2 笔订单准备发货提案",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=ui,
        synthetic_dispatch=True,
    )
    request = ToolCallRequest(tool_call_id="cross-page", name="propose_order_dispatch_batch")
    if selection_case != "retained_and_current":
        with pytest.raises(ValueError):
            decision.prepare(request)
        return
    actual = decision.prepare(request).model_dump(mode="json")["arguments"]
    assert actual["order_ids"] == [str(prior_id), str(current_id)]
    assert checked_plan(decision).dispatch_context.revision == 1
    assert checked_plan(decision).dispatch_context.candidate_snapshot_id == snapshot


@pytest.mark.parametrize("count,duplicate", [(9, False), (2, True)])
def test_cross_page_selection_cannot_exceed_eight_or_duplicate_retained_ids(
    count: int,
    duplicate: bool,
) -> None:
    identifier = uuid4()
    selection = [
        {"kind": "order", "id": str(identifier if duplicate else uuid4())} for _ in range(count)
    ]
    with pytest.raises(ValidationError):
        UiContext.model_validate(
            {
                "page": "agent",
                "selection": selection,
                "dispatch_input": {"candidate_snapshot_id": str(uuid4()), "operation": "prepare"},
            }
        )


@pytest.mark.asyncio
async def test_legacy_twenty_candidates_without_verified_cursor_have_coherent_wire_paging() -> None:
    from datetime import UTC, datetime
    from typing import cast

    from sqlalchemy.ext.asyncio import AsyncSession

    from ecommerce_agent.infrastructure.database.agent_workflows import restore_legacy_dispatch
    from ecommerce_agent.infrastructure.database.execution_models import ExecutionStepRow
    from ecommerce_agent.infrastructure.database.models import AgentRunRow
    from ecommerce_agent.security.actor import ActorContext

    plan = workflow(count=1).model_copy(update={"dispatch_context": None})
    now = datetime.now(UTC)
    root = AgentRunRow(
        id=plan.id, status="succeeded", durable_message="承运商：模拟承运商", created_at=now
    )
    ids = tuple(uuid4() for _ in range(20))
    records = [
        {"fields": [{"key": "returned_count", "value": 20}, {"key": "has_more", "value": True}]}
    ]
    records.extend(
        {
            "fields": [
                {"key": "order_id", "value": str(identifier)},
                {"key": "order_no", "value": f"ORDER-{index}"},
            ]
        }
        for index, identifier in enumerate(ids)
    )
    history = ExecutionStepRow(
        display={"output": records},
        run_id=plan.id,
        sequence=2,
        finish_fingerprint="a" * 64,
        completed_at=now,
    )

    class HistoricalSession:
        async def scalars(self, statement: object) -> tuple[ExecutionStepRow, ...]:
            return (history,)

    restored = await restore_legacy_dispatch(
        cast(AsyncSession, HistoricalSession()),
        ActorContext(uuid4(), uuid4(), "merchant"),
        root,
        plan,
        (root,),
    )
    assert restored.dispatch_context is not None
    context = restored.dispatch_context
    assert tuple(candidate.order_id for candidate in context.candidates) == ids
    assert tuple(candidate.ordinal for candidate in context.candidates) == tuple(range(1, 21))
    assert context.has_more == (context.next_cursor is not None)
    assert context.has_more is False and context.next_cursor is None


@pytest.mark.parametrize("operation", ["refresh_candidates", "next_page"])
def test_exact_snapshot_paging_controls_can_explicitly_clear_selection(operation: str) -> None:
    plan = workflow()
    context = plan.dispatch_context.model_copy(
        update={"selected_order_ids": (plan.dispatch_context.candidates[0].order_id,)}
    )
    plan = plan.model_copy(update={"dispatch_context": context})
    ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(plan.id),
            "selection": [],
            "dispatch_input": {
                "candidate_snapshot_id": str(context.candidate_snapshot_id),
                "operation": operation,
            },
        }
    )
    decision = InteractionDecision(
        "刷新待发货订单" if operation == "refresh_candidates" else "查看下一页待发货订单",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=ui,
        synthetic_dispatch=True,
    )
    assert checked_plan(decision).dispatch_context.selected_order_ids == ()
    assert checked_plan(decision).dispatch_context.revision == context.revision


@pytest.mark.parametrize(
    "shape", ["plain_chat", "no_dispatch_input", "no_snapshot", "prepare_ordinal"]
)
def test_empty_non_paging_hints_retain_selection_and_explicit_ordinal_still_wins(
    shape: str,
) -> None:
    plan = workflow()
    context = plan.dispatch_context.model_copy(
        update={"selected_order_ids": (plan.dispatch_context.candidates[0].order_id,)}
    )
    plan = plan.model_copy(update={"dispatch_context": context})
    ui = None
    if shape != "plain_chat":
        payload: dict[str, object] = {"page": "agent", "selection": [], "workflow_id": str(plan.id)}
        if shape == "no_snapshot":
            payload["dispatch_input"] = {"operation": "refresh_candidates"}
        elif shape == "prepare_ordinal":
            payload["dispatch_input"] = {
                "operation": "prepare",
                "candidate_snapshot_id": str(context.candidate_snapshot_id),
            }
        ui = UiContext.model_validate(payload)
    decision = InteractionDecision(
        "第4笔" if shape == "prepare_ordinal" else "承运商改为顺丰",
        "merchant_ops",
        SessionReferences(),
        workflow=plan,
        ui_context=ui,
        synthetic_dispatch=True,
    )
    actual = checked_plan(decision)
    expected = (
        context.candidates[3].order_id
        if shape == "prepare_ordinal"
        else context.selected_order_ids[0]
    )
    assert actual.dispatch_context.selected_order_ids == (expected,)
