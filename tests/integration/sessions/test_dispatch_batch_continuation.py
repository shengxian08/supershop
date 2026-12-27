# ruff: noqa: RUF001
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select

from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalService
from ecommerce_agent.commerce.fulfillment import FulfillmentService
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.dispatch_proposals import (
    PostgresDispatchProposalRepository,
)
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    CatalogMembershipRow,
    OrderRow,
)
from ecommerce_agent.infrastructure.database.run_proposals import PostgresRunProposals
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import FinishRunCommand, RunStatus, SessionOwner, StartedRun
from ecommerce_agent.tools.adapters.get_managed_order import GetManagedOrderTool
from ecommerce_agent.tools.adapters.list_managed_orders import ListManagedOrdersTool
from ecommerce_agent.tools.adapters.propose_order_dispatch_batch import (
    ProposeOrderDispatchBatchTool,
)
from ecommerce_agent.tools.contracts import ToolContext, to_json_object, to_json_value
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.integration.commerce.test_dispatch_batch_repository import paid_order
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service
from tests.integration.sessions.test_session_store import command
from tests.integration.sessions.test_store_hardening import success

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
LEGACY = "为待发货订单使用模拟承运商和运单号 SYNTH-TRACK-2026 准备发货提案。"


async def test_persisted_legacy_transcript_preserves_carrier_order_root_and_defers_dispatch(
    factory: Any, service: Any
) -> None:
    for _ in range(4):
        await paid_order(factory, service)
    owner = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "merchant")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    proposal_service = DispatchProposalService(PostgresDispatchProposalRepository(factory))

    async def authorize(context: ToolContext) -> bool:
        async with factory() as session:
            role = await session.scalar(
                select(CatalogMembershipRow.role).where(
                    CatalogMembershipRow.tenant_id == context.actor.tenant_id,
                    CatalogMembershipRow.customer_id == context.actor.customer_id,
                    CatalogMembershipRow.actor_subject == context.actor.subject,
                    CatalogMembershipRow.is_active.is_(True),
                )
            )
        return bool(role == "catalog_manager")

    runtime = AgentRuntime(
        model_provider=PortfolioDemoProvider(),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry(
                (
                    ListManagedOrdersTool(
                        FulfillmentService(PostgresFulfillmentRepository(factory))
                    ),
                    GetManagedOrderTool(FulfillmentService(PostgresFulfillmentRepository(factory))),
                    ProposeOrderDispatchBatchTool(proposal_service),
                )
            ),
            ToolExecutorOptions(5, 65536),
            task_authorizer=authorize,
        ),
        options=AgentRuntimeOptions(8, 6, 30, 10, 8192),
    )

    async def execute(started: Any, raw: str) -> Any:
        claim = await store.claim_next()
        assert claim is not None
        assert claim is not None and claim.started.run.run_id == started.run.run_id
        result = await runtime.run(
            run_id=started.run.run_id,
            user_message=raw,
            task_mode=started.task_mode,
            ui_context=started.ui_context,
            workflow=started.workflow,
            workflow_goal=started.workflow_goal,
            tool_context=ToolContext(
                actor=MANAGER, trace_id=started.run.trace_id, run_id=started.run.run_id
            ),
        )
        assert result.status == "success", result
        await store.finish_run(
            owner,
            FinishRunCommand(
                run_id=started.run.run_id,
                claim_token=claim.claim_token,
                status=RunStatus.SUCCEEDED,
                model_step_count=result.model_steps,
                tool_call_count=result.tool_calls,
                user_text=raw,
                assistant_text=result.answer,
                presentation=result.presentation,
                workflow=result.workflow,
            ),
        )
        return result

    first = await store.begin_run(
        replace(command(owner), durable_message=LEGACY, routing_message=LEGACY, auto_task_mode=True)
    )
    offered = await execute(first, LEGACY)
    context = offered.workflow.dispatch_context
    assert context is not None
    assert len(context.candidates) == 4
    fourth = context.candidates[3]
    raw = f"继续处理原任务：{offered.workflow.title}。本次选择：待发货订单。本次补充：第4笔"
    from ecommerce_agent.agent.models.interaction import UiContext

    resumed = await store.begin_run(
        replace(
            command(owner, session_id=first.run.session_id),
            durable_message=raw,
            routing_message=raw,
            auto_task_mode=True,
            ui_context=UiContext(page="agent", workflow_id=first.run.run_id),
        )
    )
    assert isinstance(resumed, StartedRun)
    assert resumed.task_mode == "merchant_ops"
    prepared = await execute(resumed, raw)
    assert prepared.workflow.id == first.run.run_id
    assert prepared.workflow.dispatch_context.carrier == "模拟承运商"
    assert prepared.workflow.dispatch_context.revision == 1
    assert prepared.workflow.dispatch_context.selected_order_ids == (fourth.order_id,)
    assert [step.kind for step in prepared.workflow.steps] == ["dispatch"]
    assert prepared.workflow.steps[0].status == "needs_confirmation"
    proposal_id = prepared.workflow.steps[0].proposal.proposal_id
    resumed_references = await PostgresRunProposals(factory).read(
        scope(MANAGER), resumed.run.run_id
    )
    assert [reference.proposal_id for reference in resumed_references.items] == [proposal_id]
    async with factory() as session:
        proposal = await session.scalar(
            select(DispatchProposalRow).where(DispatchProposalRow.id == proposal_id)
        )
        assert proposal is not None
        assert proposal.source_run_id == first.run.run_id
        assert proposal.order_id == fourth.order_id
        assert proposal.input_snapshot["carrier"] == "模拟承运商"
        assert proposal.input_snapshot["tracking_number"] == "SYNTH-" + proposal_id.hex.upper()
        assert (await session.get(OrderRow, (MANAGER.tenant_id, fourth.order_id))).status == "paid"
        assert (
            await session.get(AgentRunRow, (MANAGER.tenant_id, resumed.run.run_id))
        ).durable_message == raw
    assert "已发货" not in prepared.answer
    number_reply = f"订单号 {fourth.order_no}"
    same = await store.begin_run(
        replace(
            command(owner),
            durable_message=number_reply,
            ui_context=UiContext(page="agent", workflow_id=first.run.run_id),
        )
    )
    replayed = await execute(same, number_reply)
    assert replayed.workflow.steps[0].proposal.proposal_id == proposal_id
    amendment = "承运商改为顺丰"
    amended_run = await store.begin_run(
        replace(
            command(owner),
            durable_message=amendment,
            ui_context=UiContext(page="agent", workflow_id=first.run.run_id),
        )
    )
    amended = await execute(amended_run, amendment)
    assert amended.workflow.dispatch_context.revision == 2
    assert amended.workflow.dispatch_context.carrier == "顺丰"
    assert amended.workflow.dispatch_context.selected_order_ids == (fourth.order_id,)
    newer_id = amended.workflow.steps[0].proposal.proposal_id
    assert newer_id != proposal_id
    for current_run_id in (first.run.run_id, resumed.run.run_id, amended_run.run.run_id):
        current_references = await PostgresRunProposals(factory).read(
            scope(MANAGER), current_run_id
        )
        assert [reference.proposal_id for reference in current_references.items] == [newer_id]
    original = await proposal_service.get(actor=MANAGER, proposal_id=proposal_id)
    newer = await proposal_service.get(actor=MANAGER, proposal_id=newer_id)
    assert original.status == "stale" and newer.status == "pending"
    assert original.input.tracking_number != newer.input.tracking_number
    from ecommerce_agent.commerce.dispatch_proposals import DispatchBatchInput

    unrelated_batch = await proposal_service.propose_batch(
        actor=MANAGER,
        trace_id=uuid4(),
        workflow_id=uuid4(),
        input=DispatchBatchInput(
            order_ids=(fourth.order_id,), carrier="其他任务承运商", revision=1
        ),
    )
    unrelated_proposal = unrelated_batch.items[0].proposal
    assert unrelated_proposal is not None
    async with factory() as session:
        assert (await session.get(OrderRow, (MANAGER.tenant_id, fourth.order_id))).status == "paid"
    from ecommerce_agent.commerce.dispatch_proposals import ConfirmDispatchBatchInput
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository

    confirmed = await proposal_service.confirm_batch(
        actor=MANAGER,
        input=ConfirmDispatchBatchInput.model_validate(
            {"items": [{"proposal_id": str(newer_id), "digest": newer.digest}]}
        ),
    )
    assert confirmed.applied_count == 1
    current = await PostgresWorkflowRepository(factory).get(MANAGER, first.run.run_id)
    assert current.steps[0].status == "completed"
    # Even a persisted forged reference cannot cross the owned workflow source boundary.
    async with factory.begin() as session:
        row = await session.get(AgentRunRow, (MANAGER.tenant_id, amended_run.run.run_id))
        assert row is not None
        import copy

        forged = copy.deepcopy(row.workflow_plan)
        forged["steps"][0]["proposal"]["proposal_id"] = str(unrelated_proposal.proposal_id)
        row.workflow_plan = forged
    blocked = await PostgresRunProposals(factory).read(scope(MANAGER), resumed.run.run_id)
    assert blocked.items == ()


async def test_dispatch_source_chat_is_pinned_when_omitted_and_other_chat_rejected(
    factory: Any,
) -> None:
    from ecommerce_agent.agent.models.interaction import UiContext
    from tests.unit.test_dispatch_workflow_context import workflow

    owner = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "merchant")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    source = await store.begin_run(replace(command(owner), durable_message=LEGACY))
    claim = await store.claim_next()
    assert claim is not None
    plan = workflow().model_copy(update={"id": source.run.run_id})
    await store.finish_run(
        owner, replace(success(source.run.run_id), claim_token=claim.claim_token, workflow=plan)
    )
    other = await store.begin_run(replace(command(owner), durable_message="无关的新会话"))
    other_claim = await store.claim_next()
    assert other_claim is not None
    await store.finish_run(
        owner, replace(success(other.run.run_id), claim_token=other_claim.claim_token)
    )
    ui = UiContext(page="agent", workflow_id=source.run.run_id)
    with pytest.raises(SessionStoreError) as conflict:
        await store.begin_run(
            replace(
                command(owner, session_id=other.run.session_id),
                durable_message="第4笔",
                ui_context=ui,
            )
        )
    assert conflict.value.code is SessionStoreErrorCode.REQUEST_CONFLICT
    resumed = await store.begin_run(replace(command(owner), durable_message="第4笔", ui_context=ui))
    assert isinstance(resumed, StartedRun)
    assert resumed.run.session_id == source.run.session_id


async def test_foreign_subject_cannot_restore_dispatch_context_or_source_chat(factory: Any) -> None:
    from ecommerce_agent.agent.models.interaction import UiContext
    from tests.unit.test_dispatch_workflow_context import workflow

    owner = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "merchant")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    source = await store.begin_run(replace(command(owner), durable_message=LEGACY))
    claim = await store.claim_next()
    assert claim is not None
    await store.finish_run(
        owner,
        replace(
            success(source.run.run_id),
            claim_token=claim.claim_token,
            workflow=workflow().model_copy(update={"id": source.run.run_id}),
        ),
    )
    foreign = SessionOwner(owner.tenant_id, owner.customer_id, "another-subject")
    with pytest.raises(SessionStoreError) as hidden:
        await store.begin_run(
            replace(
                command(foreign),
                durable_message="第4笔",
                ui_context=UiContext(page="agent", workflow_id=source.run.run_id),
            )
        )
    assert hidden.value.code is SessionStoreErrorCode.SESSION_NOT_FOUND


@pytest.mark.parametrize("truncated_latest", [False, True])
async def test_legacy_snapshot_recovers_only_owned_shown_candidates_and_carrier_amendments(
    factory: Any, service: Any, truncated_latest: bool
) -> None:
    from datetime import UTC, datetime

    from ecommerce_agent.agent.models.interaction import UiContext
    from ecommerce_agent.execution.projection import tool_output
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.execution_models import ExecutionStepRow
    from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
    from tests.unit.test_dispatch_workflow_context import workflow

    for _ in range(21):
        await paid_order(factory, service)
    owner = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "merchant")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    source = await store.begin_run(replace(command(owner), durable_message=LEGACY))
    claim = await store.claim_next()
    assert claim is not None
    old = workflow().model_copy(update={"id": source.run.run_id, "dispatch_context": None})
    page = await PostgresFulfillmentRepository(factory).orders(scope(MANAGER), None)
    request = ToolCallRequest(
        tool_call_id="old-real-list",
        name="list_managed_orders",
        arguments=to_json_object({"cursor": None}),
    )
    display = tool_output(
        request,
        ToolSuccess(
            tool_call_id=request.tool_call_id,
            tool_name=request.name,
            output=to_json_value(page.model_dump(mode="json")),
        ),
    )
    now = datetime.now(UTC)
    async with factory.begin() as session:
        session.add(
            ExecutionStepRow(
                tenant_id=MANAGER.tenant_id,
                run_id=source.run.run_id,
                sequence=2,
                model_step=1,
                kind="tool",
                tool_name="list_managed_orders",
                access="manager",
                status="succeeded",
                started_at=now,
                completed_at=now,
                duration_ms=1,
                error=None,
                display=display.model_dump(mode="json"),
                content_bytes=100,
                start_fingerprint="a" * 64,
                finish_fingerprint="b" * 64,
            )
        )
        if truncated_latest:
            session.add(
                ExecutionStepRow(
                    tenant_id=MANAGER.tenant_id,
                    run_id=source.run.run_id,
                    sequence=4,
                    model_step=2,
                    kind="tool",
                    tool_name="list_managed_orders",
                    access="manager",
                    status="succeeded",
                    started_at=now,
                    completed_at=now,
                    duration_ms=1,
                    error=None,
                    display=display.model_copy(update={"truncated": True}).model_dump(mode="json"),
                    content_bytes=100,
                    start_fingerprint="c" * 64,
                    finish_fingerprint="d" * 64,
                )
            )
    await store.finish_run(
        owner, replace(success(source.run.run_id), claim_token=claim.claim_token, workflow=old)
    )
    changed = await store.begin_run(
        replace(
            command(owner),
            durable_message="承运商改为顺丰",
            ui_context=UiContext(page="agent", workflow_id=source.run.run_id),
        )
    )
    next_claim = await store.claim_next()
    assert next_claim is not None
    await store.finish_run(
        owner,
        replace(success(changed.run.run_id), claim_token=next_claim.claim_token, workflow=old),
    )
    unrelated = await store.begin_run(
        replace(command(owner), durable_message="承运商改为其他店铺承运商")
    )
    unrelated_claim = await store.claim_next()
    assert unrelated_claim is not None
    await store.finish_run(
        owner, replace(success(unrelated.run.run_id), claim_token=unrelated_claim.claim_token)
    )
    restored = await store.begin_run(
        replace(
            command(owner),
            durable_message="第4笔",
            ui_context=UiContext(page="agent", workflow_id=source.run.run_id),
        )
    )
    assert isinstance(restored, StartedRun)
    assert restored.workflow is not None
    context = restored.workflow.dispatch_context
    assert context is not None
    assert [item.order_id for item in context.candidates] == (
        [] if truncated_latest else [item.order_id for item in page.items]
    )
    assert context.carrier == "顺丰" and context.revision == 2
    assert context.has_more is False and context.next_cursor is None
    projected = await PostgresWorkflowRepository(factory).get(MANAGER, source.run.run_id)
    assert projected.dispatch_context is not None
    assert projected.dispatch_context.candidate_snapshot_id == context.candidate_snapshot_id


@pytest.mark.parametrize("state", ["closed", "deleted", "role_revoked"])
async def test_dispatch_source_state_cannot_create_a_replacement_chat(
    factory: Any, state: str
) -> None:
    from ecommerce_agent.agent.models.interaction import UiContext
    from ecommerce_agent.infrastructure.database.models import AgentSessionRow
    from tests.unit.test_dispatch_workflow_context import workflow

    owner = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "merchant")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    source = await store.begin_run(replace(command(owner), durable_message=LEGACY))
    claim = await store.claim_next()
    assert claim is not None
    await store.finish_run(
        owner,
        replace(
            success(source.run.run_id),
            claim_token=claim.claim_token,
            workflow=workflow().model_copy(update={"id": source.run.run_id}),
        ),
    )
    if state == "deleted":
        await store.delete_session(owner, source.run.session_id)
    else:
        async with factory.begin() as session:
            if state == "closed":
                row = await session.get(AgentSessionRow, (owner.tenant_id, source.run.session_id))
                assert row is not None
                row.status = "closed"
            else:
                row = await session.scalar(
                    select(CatalogMembershipRow).where(
                        CatalogMembershipRow.tenant_id == owner.tenant_id,
                        CatalogMembershipRow.customer_id == owner.customer_id,
                        CatalogMembershipRow.actor_subject == owner.subject,
                    )
                )
                assert row is not None
                row.is_active = False
    with pytest.raises(SessionStoreError) as denied:
        await store.begin_run(
            replace(
                command(owner),
                durable_message="第4笔",
                ui_context=UiContext(page="agent", workflow_id=source.run.run_id),
            )
        )
    assert (
        denied.value.code
        is {
            "closed": SessionStoreErrorCode.SESSION_CLOSED,
            "deleted": SessionStoreErrorCode.SESSION_NOT_FOUND,
            "role_revoked": SessionStoreErrorCode.ACTOR_NOT_PROVISIONED,
        }[state]
    )


@pytest.mark.parametrize(
    "message",
    [
        "不要准备发货提案",
        "先不准备发货",
        "不要发货",
        "只看看订单",
        "能不能准备发货提案",
    ],
)
async def test_negative_frontend_resume_cannot_write_through_real_batch_adapter(
    factory: Any,
    service: Any,
    message: str,
) -> None:
    from sqlalchemy import func

    from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
    from ecommerce_agent.agent.models.interaction import DispatchCandidate, UiContext
    from ecommerce_agent.infrastructure.database.models import ShipmentRow
    from ecommerce_agent.tools.contracts import ToolCallRequest
    from tests.agent.runtime.test_interaction_workflows import Provider
    from tests.unit.test_dispatch_workflow_context import workflow

    _, paid, _ = await paid_order(factory, service)
    async with factory() as session:
        order = await session.get(OrderRow, (MANAGER.tenant_id, paid.order_id))
        assert order is not None
        order_no = order.order_no
    plan = workflow(count=1)
    plan = plan.model_copy(
        update={
            "dispatch_context": plan.dispatch_context.model_copy(
                update={
                    "candidates": (
                        DispatchCandidate(order_id=paid.order_id, order_no=order_no, ordinal=1),
                    ),
                    "selected_order_ids": (paid.order_id,),
                    "has_more": False,
                    "next_cursor": None,
                }
            )
        }
    )
    raw = f"继续处理原任务：{plan.title}\n本次补充：{message}；为选中的 1 笔订单准备发货提案"
    ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(plan.id),
            "selection": [{"kind": "order", "id": str(paid.order_id)}],
            "dispatch_input": {
                "candidate_snapshot_id": str(plan.dispatch_context.candidate_snapshot_id),
                "operation": "prepare",
            },
        }
    )
    provider = Provider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="unauthorized",
                    name="propose_order_dispatch_batch",
                    arguments=to_json_object(
                        {
                            "order_ids": [str(paid.order_id)],
                            "carrier": plan.dispatch_context.carrier,
                            "revision": 1,
                        }
                    ),
                )
            ),
            ModelAnswer(content='{"outcome":"answer","content":"已准备","facts":[]}'),
        ]
    )

    async def authorize(context: ToolContext) -> bool:
        return True

    runtime = AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry(
                (
                    ProposeOrderDispatchBatchTool(
                        DispatchProposalService(PostgresDispatchProposalRepository(factory))
                    ),
                )
            ),
            ToolExecutorOptions(5, 65536),
            task_authorizer=authorize,
        ),
        options=AgentRuntimeOptions(6, 5, 30, 10, 8192),
    )
    run_id = uuid4()
    result = await runtime.run(
        run_id=run_id,
        user_message=raw,
        task_mode="merchant_ops",
        workflow=plan,
        workflow_goal=LEGACY,
        ui_context=ui,
        tool_context=ToolContext(actor=MANAGER, trace_id=uuid4(), run_id=run_id),
    )
    assert result.status == "success"
    assert result.workflow is not None
    assert all(step.proposal is None for step in result.workflow.steps)
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(DispatchProposalRow)) == 0
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 0
        order = await session.get(OrderRow, (MANAGER.tenant_id, paid.order_id))
        assert order is not None and order.status == "paid"


@pytest.mark.parametrize("clear_operation", [None, "refresh_candidates", "next_page"])
async def test_real_candidate_pages_retain_prior_selection_when_preparing_mixed_page_batch(
    factory: Any,
    service: Any,
    clear_operation: str | None,
) -> None:
    from sqlalchemy import func

    from ecommerce_agent.agent.models.interaction import UiContext
    from ecommerce_agent.infrastructure.database.models import ShipmentRow

    for _ in range(21):
        await paid_order(factory, service)

    async def authorize(context: ToolContext) -> bool:
        return True

    runtime = AgentRuntime(
        model_provider=PortfolioDemoProvider(),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry(
                (
                    ListManagedOrdersTool(
                        FulfillmentService(PostgresFulfillmentRepository(factory))
                    ),
                    ProposeOrderDispatchBatchTool(
                        DispatchProposalService(PostgresDispatchProposalRepository(factory))
                    ),
                )
            ),
            ToolExecutorOptions(5, 65536),
            task_authorizer=authorize,
        ),
        options=AgentRuntimeOptions(8, 6, 30, 10, 8192),
    )

    async def run(message: str, plan: Any = None, ui: UiContext | None = None) -> Any:
        run_id = uuid4()
        result = await runtime.run(
            run_id=run_id,
            user_message=message,
            task_mode="merchant_ops",
            workflow=plan,
            workflow_goal=LEGACY if plan else None,
            ui_context=ui,
            tool_context=ToolContext(actor=MANAGER, trace_id=uuid4(), run_id=run_id),
        )
        assert result.status == "success", result
        assert result.workflow is not None and result.workflow.dispatch_context is not None
        return result.workflow

    first = await run(LEGACY)
    assert len(first.dispatch_context.candidates) == 20
    assert first.dispatch_context.has_more and first.dispatch_context.next_cursor
    old_id = first.dispatch_context.candidates[0].order_id
    refresh_ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(first.id),
            "selection": [{"kind": "order", "id": str(old_id)}],
            "dispatch_input": {
                "candidate_snapshot_id": str(first.dispatch_context.candidate_snapshot_id),
                "operation": "refresh_candidates",
            },
        }
    )
    first = await run("刷新待发货订单", first, refresh_ui)
    assert first.dispatch_context.selected_order_ids == (old_id,)
    if clear_operation == "refresh_candidates":
        clear_ui = UiContext.model_validate(
            {
                "page": "agent",
                "workflow_id": str(first.id),
                "selection": [],
                "dispatch_input": {
                    "candidate_snapshot_id": str(first.dispatch_context.candidate_snapshot_id),
                    "operation": "refresh_candidates",
                },
            }
        )
        first = await run("刷新待发货订单", first, clear_ui)
        assert first.dispatch_context.selected_order_ids == ()
    next_ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(first.id),
            "selection": [] if clear_operation else [{"kind": "order", "id": str(old_id)}],
            "dispatch_input": {
                "candidate_snapshot_id": str(first.dispatch_context.candidate_snapshot_id),
                "operation": "next_page",
            },
        }
    )
    second = await run("查看下一页待发货订单", first, next_ui)
    assert len(second.dispatch_context.candidates) == 1
    assert second.dispatch_context.selected_order_ids == (() if clear_operation else (old_id,))
    assert (
        second.dispatch_context.candidate_snapshot_id
        != first.dispatch_context.candidate_snapshot_id
    )
    assert not second.dispatch_context.has_more and second.dispatch_context.next_cursor is None
    current_id = second.dispatch_context.candidates[0].order_id
    assert current_id != old_id
    prepare_ui = UiContext.model_validate(
        {
            "page": "agent",
            "workflow_id": str(first.id),
            "selection": ([] if clear_operation else [{"kind": "order", "id": str(old_id)}])
            + [{"kind": "order", "id": str(current_id), "label": "PAGE-2"}],
            "dispatch_input": {
                "candidate_snapshot_id": str(second.dispatch_context.candidate_snapshot_id),
                "operation": "prepare",
            },
        }
    )
    expected_ids = (current_id,) if clear_operation else (old_id, current_id)
    prepared = await run(f"为选中的 {len(expected_ids)} 笔订单准备发货提案", second, prepare_ui)
    assert prepared.id == first.id
    assert prepared.dispatch_context.selected_order_ids == expected_ids
    assert prepared.dispatch_context.revision == 1
    assert [step.target.id for step in prepared.steps] == list(expected_ids)
    assert all(
        step.proposal is not None and step.status == "needs_confirmation" for step in prepared.steps
    )
    async with factory() as session:
        proposals = tuple(await session.scalars(select(DispatchProposalRow)))
        assert {proposal.order_id for proposal in proposals} == set(expected_ids)
        assert all(proposal.source_run_id == first.id for proposal in proposals)
        assert await session.scalar(select(func.count()).select_from(ShipmentRow)) == 0
