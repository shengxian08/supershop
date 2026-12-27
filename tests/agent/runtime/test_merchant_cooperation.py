import asyncio
import json
from collections.abc import Mapping
from uuid import uuid4

import pytest
from pydantic import BaseModel

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
)
from ecommerce_agent.agent.models.preferences import ReasoningEffort
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.execution.context import step_observer
from ecommerce_agent.execution.models import StepEvent
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import JsonValue, ToolCallRequest, ToolContext, ToolDefinition
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool


@pytest.mark.asyncio
@pytest.mark.parametrize("reasoning_effort", [None, "low", "medium", "high", "xhigh"])
async def test_independent_specialists_share_budget_and_cannot_prepare_proposals(
    reasoning_effort: ReasoningEffort | None,
) -> None:
    requests: list[ModelRequest] = []
    events: list[StepEvent] = []

    async def observe(event: StepEvent) -> None:
        events.append(event)

    async def authorize(context: ToolContext) -> bool:
        return True

    class Provider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            await asyncio.sleep(0)
            return ModelAnswer(content='{"outcome":"unknown","content":"缺少商品标识"}')

    runtime = AgentRuntime(
        model_provider=Provider(),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry((StubTool("get_managed_product"), StubTool("propose_catalog_change"))),
            ToolExecutorOptions(1, 4096),
            task_authorizer=authorize,
        ),
        options=AgentRuntimeOptions(3, 2, 10, 2, 4096, merchant_strategy="multi"),
    )
    token = step_observer.set(observe)
    try:
        result = await runtime.run(
            run_id=uuid4(),
            user_message="优化内容",
            task_mode="merchant_ops",
            reasoning_effort=reasoning_effort,
            tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4(), subject="trusted")),
        )
    finally:
        step_observer.reset(token)
    assert result.model_steps == 3 and len(requests) == 3
    assert [request.reasoning_effort for request in requests] == [reasoning_effort] * 3
    assert isinstance(requests[0].messages[0], SystemMessage)
    assert isinstance(requests[1].messages[0], SystemMessage)
    assert "CONTENT_SPECIALIST" in requests[0].messages[0].content
    assert "FACT_CHECKER" in requests[1].messages[0].content
    assert all("propose_catalog_change" not in {t.name for t in r.tools} for r in requests[:2])
    # A checker with no verified facts cannot authorize a modification proposal.
    assert "propose_catalog_change" not in {t.name for t in requests[2].tools}
    assert {e.sequence for e in events} == {1, 3, 5}
    assert result.usage is not None and result.usage.model_calls == 3
    assert isinstance(result, AgentRunSuccess)
    assert result.presentation is not None
    block = result.presentation.blocks[-1]
    assert isinstance(block, TaskOutcomeBlock)
    assert len(block.data.subtasks) == 2


@pytest.mark.asyncio
async def test_specialist_cancellation_propagates_to_both_loops() -> None:
    started = asyncio.Event()
    stopped = 0

    async def authorize(context: ToolContext) -> bool:
        return True

    class Provider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            nonlocal stopped
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped += 1
            raise AssertionError

    runtime = AgentRuntime(
        model_provider=Provider(),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry(), ToolExecutorOptions(1, 4096), task_authorizer=authorize
        ),
        options=AgentRuntimeOptions(4, 2, 10, 2, 4096, merchant_strategy="multi"),
    )
    task = asyncio.create_task(
        runtime.run(
            run_id=uuid4(),
            user_message="优化",
            task_mode="merchant_ops",
            tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4(), subject="trusted")),
        )
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped == 1  # The dependent checker must never start after cancellation.


@pytest.mark.asyncio
async def test_checker_receives_actual_draft_and_reads_facts_in_its_own_loop() -> None:
    draft = "公开草稿:便捷的日常商品"
    requested_roles: list[str] = []

    class Fact(BaseModel):
        name: str = "公开测试商品"
        price_minor: int = 100

    class FactTool(StubTool):
        @property
        def definition(self) -> ToolDefinition:
            return super().definition.model_copy(update={"read_only": True})

        async def invoke(
            self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
        ) -> BaseModel:
            self.calls.append((context, dict(arguments)))
            return Fact()

    async def authorize(context: ToolContext) -> bool:
        return True

    class Provider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            system = request.messages[0]
            assert isinstance(system, SystemMessage)
            if system.content.startswith("CONTENT_SPECIALIST"):
                role = "content"
            elif system.content.startswith("FACT_CHECKER"):
                role = "checker"
                assert draft in request.model_dump_json()
            else:
                # A request to draft copy has not requested a saved mutation proposal.
                assert "propose_catalog_change" not in {tool.name for tool in request.tools}
                return ModelAnswer(content='{"outcome":"unknown","content":"草稿等待确认"}')
            results = [m.result for m in request.messages if isinstance(m, ToolResultMessage)]
            if not results:
                requested_roles.append(role)
                return ModelToolCall(
                    request=ToolCallRequest(
                        tool_call_id="same-local-id",
                        name="get_managed_product",
                        arguments={},
                    )
                )
            assert results[-1].tool_call_id == "same-local-id"
            return ModelAnswer(
                content=json.dumps(
                    {
                        "outcome": "answer",
                        "content": draft if role == "content" else "已独立核对草稿来源",
                        "facts": [
                            {
                                "tool_call_id": "same-local-id",
                                "path": "name",
                                "value": "公开测试商品",
                            }
                        ],
                    }
                )
            )

    fact_tool = FactTool("get_managed_product")
    runtime = AgentRuntime(
        model_provider=Provider(),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry((fact_tool, StubTool("propose_catalog_change"))),
            ToolExecutorOptions(1, 4096),
            task_authorizer=authorize,
        ),
        options=AgentRuntimeOptions(5, 4, 10, 2, 4096, merchant_strategy="multi"),
    )
    result = await runtime.run(
        run_id=uuid4(),
        user_message="为商品拟文案",
        task_mode="merchant_ops",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4(), subject="trusted")),
    )
    assert isinstance(result, AgentRunSuccess)
    assert requested_roles == ["content", "checker"] and len(fact_tool.calls) == 2
    assert result.model_steps == 5 and result.tool_calls == 2
    assert result.presentation is not None
    block = result.presentation.blocks[-1]
    assert isinstance(block, TaskOutcomeBlock) and draft in str(block.data.subtasks)
