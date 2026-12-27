# ruff: noqa: RUF001
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from ecommerce_agent.agent.application.contracts import RequestContext
from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalService
from ecommerce_agent.commerce.fulfillment import FulfillmentService
from ecommerce_agent.infrastructure.database.dispatch_proposal_models import DispatchProposalRow
from ecommerce_agent.infrastructure.database.dispatch_proposals import (
    PostgresDispatchProposalRepository,
)
from ecommerce_agent.infrastructure.database.execution_models import ExecutionStepRow
from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.models import AgentRunRow, OrderRow
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_DISPATCH_PROMPT
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.sessions.models import RunStatus, SessionOwner
from ecommerce_agent.sessions.progress import SAFE_TOOLS, Progress, SafeToolName
from ecommerce_agent.tools.adapters.list_managed_orders import ListManagedOrdersTool
from ecommerce_agent.tools.adapters.propose_order_dispatch_batch import (
    ProposeOrderDispatchBatchTool,
)
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext, to_json_object
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_interaction_workflows import Provider
from tests.integration.commerce.test_dispatch_batch_repository import paid_order
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service
from tests.integration.sessions.test_session_store import command

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("name", sorted(SAFE_TOOLS))
async def test_runtime_progress_names_remain_compatible_with_existing_database_schema(
    factory: Any, name: str, durable: bool
) -> None:
    owner = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "merchant")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    started = await store.begin_run(
        replace(command(owner), durable_message="progress regression" if durable else None)
    )
    progress = Progress(
        stage="tool",
        model_step_count=2,
        tool_call_count=2,
        tool_name=cast(SafeToolName, name),
        usage=RunUsage(model_calls=2),
    )
    if durable:
        claim = await store.claim_next()
        assert claim is not None
        result = await store.update_claim_progress(
            owner, started.run.client_request_id, progress, claim.claim_token
        )
    else:
        result = await store.update_progress(owner, started.run.client_request_id, progress)
    assert result.status is RunStatus.RUNNING
    assert result.model_step_count == result.tool_call_count == 2
    assert result.stage == "tool" and result.progress_sequence > 0
    async with factory() as session:
        row = await session.get(AgentRunRow, (owner.tenant_id, started.run.run_id))
        assert row is not None
        assert row.tool_name == (None if name == "propose_order_dispatch_batch" else name)


@pytest.mark.parametrize("premature", [False, True])
async def test_durable_dispatch_worker_preserves_selection_and_records_batch_without_shipping(
    factory: Any, service: Any, premature: bool
) -> None:
    for _ in range(4):
        await paid_order(factory, service)
    owner = SessionOwner(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or "merchant")
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    provider: Any = PortfolioDemoProvider()
    if premature:
        provider = Provider(
            [
                ModelToolCall(
                    request=ToolCallRequest(tool_call_id="list", name="list_managed_orders")
                ),
                ModelToolCall(
                    request=ToolCallRequest(
                        tool_call_id="premature",
                        name="propose_order_dispatch_batch",
                        arguments=to_json_object(
                            {"order_ids": [str(uuid4())], "carrier": "模拟承运商", "revision": 1}
                        ),
                    )
                ),
                ModelAnswer(content='{"outcome":"needs_input","content":"请选择订单","facts":[]}'),
            ]
        )

    async def authorize(context: ToolContext) -> bool:
        return context.actor == MANAGER

    runtime = AgentRuntime(
        model_provider=provider,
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
    chat = PersistentAgentChatService(
        runtime,
        store,
        step_store=PostgresStepStore(factory),
        auto_task_routing=True,
    )
    first_id = uuid4()
    first = await chat.submit(
        context=RequestContext(uuid4(), uuid4(), MANAGER),
        message=PORTFOLIO_DISPATCH_PROMPT,
        client_request_id=first_id,
    )
    assert await chat.work_once()
    first_status = await store.get_request(owner, first_id)
    assert first_status.status is RunStatus.SUCCEEDED, first_status.failure_category
    offered = await chat.get_result(MANAGER, first_id, uuid4())
    plan = offered.run.workflow
    assert plan is not None and plan.dispatch_context is not None
    assert len(plan.dispatch_context.candidates) == 4
    assert plan.dispatch_context.selected_order_ids == ()

    if not premature:
        followup_id = uuid4()
        await chat.submit(
            context=RequestContext(uuid4(), uuid4(), MANAGER),
            message="继续处理原任务：准备订单发货\n本次补充：4",
            client_request_id=followup_id,
            ui_context=UiContext.model_validate(
                {
                    "page": "agent",
                    "workflow_id": str(first.run_id),
                    "dispatch_input": {
                        "candidate_snapshot_id": str(plan.dispatch_context.candidate_snapshot_id)
                    },
                }
            ),
        )
        assert await chat.work_once()
        status = await store.get_request(owner, followup_id)
        assert status.status is RunStatus.SUCCEEDED, status.failure_category
        prepared = await chat.get_result(MANAGER, followup_id, uuid4())
        assert prepared.run.session_id == first.session_id
        assert prepared.run.workflow is not None
        assert prepared.run.workflow.steps[0].proposal is not None
        async with factory() as session:
            rows = list(await session.scalars(select(DispatchProposalRow)))
            assert len(rows) == 1 and rows[0].status == "pending"
            assert rows[0].order_id == plan.dispatch_context.candidates[3].order_id
            calls = list(
                await session.scalars(
                    select(ExecutionStepRow).where(
                        ExecutionStepRow.run_id == status.run_id,
                        ExecutionStepRow.tool_name == "propose_order_dispatch_batch",
                    )
                )
            )
            assert calls and all(row.status == "succeeded" for row in calls)
    else:
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(DispatchProposalRow)) == 0
    async with factory() as session:
        assert set(await session.scalars(select(OrderRow.status))) == {"paid"}
