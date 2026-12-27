# ruff: noqa: RUF001
from typing import Literal, cast
from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelProvider,
    ModelToolCall,
    UserMessage,
)
from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolCallRequest,
    ToolContext,
    to_json_object,
    to_mutable_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_interaction_workflows import Provider, StubTool
from tests.unit.test_dispatch_workflow_context import dispatch_proposal, workflow


def runtime(
    provider: ModelProvider,
    *tools: StubTool,
    allowed: bool = True,
    strategy: Literal["single", "multi"] = "single",
) -> AgentRuntime:

    async def authorize(context: ToolContext) -> bool:
        return allowed

    return AgentRuntime(
        model_provider=provider,
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry(tools), ToolExecutorOptions(1, 8192), task_authorizer=authorize
        ),
        options=AgentRuntimeOptions(6, 5, 10, 2, 8192, merchant_strategy=strategy),
    )


@pytest.mark.asyncio
async def test_pasted_legacy_supplement_uses_batch_carrier_root_and_original_snapshot() -> None:
    plan = workflow()
    order_id = plan.dispatch_context.candidates[3].order_id
    proposal_id = uuid4()
    tool = StubTool(
        "propose_order_dispatch_batch",
        output=cast(
            dict[str, JsonValue],
            to_mutable_json_object(
                to_json_object(
                    {
                        "items": [
                            {
                                "order_id": str(order_id),
                                "status": "prepared",
                                "error_code": None,
                                "proposal": dispatch_proposal(plan, order_id, proposal_id),
                            }
                        ]
                    }
                )
            ),
        ),
    )
    provider = Provider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="b",
                    name=tool.definition.name,
                    arguments=to_json_object(
                        {"order_ids": [str(uuid4())], "carrier": "模型猜测", "revision": 999}
                    ),
                )
            ),
            ModelAnswer(content='{"outcome":"answer","content":"已发货","facts":[]}'),
        ]
    )
    raw = f"继续处理原任务：{plan.title}。本次选择：订单。本次补充：第4笔"
    result = await runtime(provider, tool).run(
        run_id=uuid4(),
        user_message=raw,
        task_mode="aftersales",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4())),
        workflow=plan,
        workflow_goal="为待发货订单使用作品集模拟承运商和运单号 SYNTH-TRACK-2026 准备发货提案。",
    )
    assert result.status == "success"
    assert result.workflow is not None
    assert result.workflow.dispatch_context is not None
    assert len(tool.calls) == 1
    context, arguments = tool.calls[0]
    assert context.operation_run_id == plan.id
    assert context.task_mode == "merchant_ops"
    assert arguments["order_ids"] == (str(order_id),)
    assert arguments["carrier"] == "作品集模拟承运商"
    assert arguments["revision"] == 1
    assert result.workflow.steps[0].proposal is not None
    assert result.workflow.steps[0].proposal.proposal_id == proposal_id
    assert result.workflow.steps[0].status == "needs_confirmation"
    assert "已发货" not in result.answer
    last_message = provider.requests[0].messages[-1]
    assert isinstance(last_message, UserMessage) and last_message.content == raw


@pytest.mark.asyncio
async def test_browser_dispatch_context_does_not_enable_synthetic_tool_or_erase_manual_fields() -> (
    None
):
    manual = StubTool("propose_order_dispatch")
    provider = Provider(
        [ModelAnswer(content='{"outcome":"needs_input","content":"请补充信息","facts":[]}')]
    )
    result = await runtime(provider, manual).run(
        run_id=uuid4(),
        user_message="为订单准备发货提案",
        task_mode="merchant_ops",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4())),
        ui_context=UiContext.model_validate(
            {"page": "merchant", "dispatch_input": {"carrier": "顺丰"}}
        ),
    )
    assert result.status == "success"
    assert result.workflow is not None
    assert result.workflow.dispatch_context is None
    assert "tracking_number" in result.workflow.steps[0].missing_fields


@pytest.mark.asyncio
async def test_registered_demo_capability_pins_new_shortcut_and_asks_selection() -> None:
    from ecommerce_agent.portfolio.fixtures import PORTFOLIO_DISPATCH_PROMPT
    from ecommerce_agent.portfolio.provider import PortfolioDemoProvider

    order_id = uuid4()
    listed = StubTool(
        "list_managed_orders",
        output=cast(
            dict[str, JsonValue],
            to_mutable_json_object(
                to_json_object(
                    {
                        "items": [
                            {"order_id": str(order_id), "order_no": "DEMO-1", "status": "paid"}
                        ],
                        "has_more": False,
                        "next_cursor": None,
                    }
                )
            ),
        ),
    )
    batch = StubTool("propose_order_dispatch_batch")
    result = await runtime(PortfolioDemoProvider(), listed, batch, strategy="multi").run(
        run_id=uuid4(),
        user_message=PORTFOLIO_DISPATCH_PROMPT,
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4())),
    )
    assert result.status == "success"
    assert result.workflow is not None
    assert result.workflow.dispatch_context is not None
    assert len(listed.calls) == 1
    assert listed.calls[0][0].task_mode == "merchant_ops"
    assert listed.calls[0][1]["dispatchable_only"] is True
    assert not batch.calls
    assert result.workflow.dispatch_context.candidates[0].order_id == order_id
    assert result.workflow.dispatch_context.carrier == "作品集模拟承运商"
    assert result.workflow.dispatch_context.selected_order_ids == ()
    assert "选择" in result.answer


@pytest.mark.asyncio
async def test_revoked_merchant_role_cannot_prepare_or_disclose_batch() -> None:
    tool = StubTool("propose_order_dispatch_batch")
    provider = Provider([ModelAnswer(content="不会调用")])
    result = await runtime(provider, tool, allowed=False).run(
        run_id=uuid4(),
        user_message="选择1-4",
        workflow=workflow(),
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4())),
    )
    assert result.status == "error" and result.error.code == "TASK_ACCESS_DENIED"
    assert not provider.requests and (not tool.calls)


@pytest.mark.asyncio
async def test_synthetic_mode_blocks_model_attempt_to_use_legacy_fixed_tracking_tool() -> None:
    manual = StubTool("propose_order_dispatch")
    batch = StubTool("propose_order_dispatch_batch")
    plan = workflow()
    provider = Provider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="unsafe",
                    name=manual.definition.name,
                    arguments=to_json_object(
                        {
                            "order_id": str(plan.dispatch_context.candidates[0].order_id),
                            "carrier": "作品集模拟承运商",
                            "tracking_number": "SYNTH-TRACK-2026",
                        }
                    ),
                )
            ),
            ModelAnswer(content='{"outcome":"answer","content":"已发货","facts":[]}'),
        ]
    )
    result = await runtime(provider, manual, batch).run(
        run_id=uuid4(),
        user_message="选择1",
        workflow=plan,
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4())),
    )
    assert result.status == "success"
    assert result.workflow is not None
    assert result.workflow.dispatch_context is not None
    assert not manual.calls and (not batch.calls)
    assert manual.definition.name not in {tool.name for tool in provider.requests[0].tools}
    assert result.workflow.steps[0].proposal is None
    assert "已发货" not in result.answer


@pytest.mark.asyncio
async def test_production_manual_tool_keeps_explicit_real_tracking_number() -> None:
    order_id, proposal_id = (uuid4(), uuid4())
    manual = StubTool(
        "propose_order_dispatch",
        output=cast(
            dict[str, JsonValue],
            to_mutable_json_object(
                to_json_object(
                    {
                        "proposal_id": str(proposal_id),
                        "status": "pending",
                        "requires_explicit_confirmation": True,
                    }
                )
            ),
        ),
    )
    provider = Provider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="manual",
                    name=manual.definition.name,
                    arguments=to_json_object(
                        {
                            "order_id": str(order_id),
                            "carrier": "顺丰",
                            "tracking_number": "REAL-123",
                        }
                    ),
                )
            ),
            ModelAnswer(content='{"outcome":"answer","content":"提案待确认","facts":[]}'),
        ]
    )
    result = await runtime(provider, manual).run(
        run_id=uuid4(),
        user_message=f"为订单 {order_id} 准备发货提案，承运商：顺丰，运单号：REAL-123",
        task_mode="merchant_ops",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4())),
    )
    assert result.status == "success"
    assert result.workflow is not None
    assert manual.calls[0][1]["tracking_number"] == "REAL-123"
    assert result.workflow.dispatch_context is None
    assert result.workflow.steps[0].proposal is not None
    assert result.workflow.steps[0].proposal.proposal_id == proposal_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "不要准备发货提案，只看看订单",
        "先不准备发货",
        "不要发货",
        "先别准备",
        "不要准备发货提案，只选第4笔看看",
        "只看看第4笔订单",
        "第4笔可以发货吗",
    ],
)
@pytest.mark.parametrize("retained_selection", [False, True])
@pytest.mark.parametrize("frontend_count", [False, True])
async def test_model_cannot_write_after_current_user_restricts_dispatch_preparation(
    message: str,
    retained_selection: bool,
    frontend_count: bool,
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
    if frontend_count:
        message += "；为选中的 1 笔订单准备发货提案"
    raw = f"继续处理原任务：{plan.title}\n本次补充：{message}"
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
    batch = StubTool("propose_order_dispatch_batch")
    provider = Provider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="unauthorized",
                    name=batch.definition.name,
                    arguments=to_json_object(
                        {
                            "order_ids": [str(selected)],
                            "carrier": plan.dispatch_context.carrier,
                            "revision": 1,
                        }
                    ),
                )
            ),
            ModelAnswer(content='{"outcome":"answer","content":"已准备","facts":[]}'),
        ]
    )
    result = await runtime(provider, batch).run(
        run_id=uuid4(),
        user_message=raw,
        workflow=plan,
        ui_context=ui,
        workflow_goal="为待发货订单使用作品集模拟承运商准备发货提案。",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4())),
    )
    assert not batch.calls
    assert all(
        batch.definition.name not in {tool.name for tool in request.tools}
        for request in provider.requests
    )
    assert result.workflow is not None
    assert all(step.proposal is None for step in result.workflow.steps)
