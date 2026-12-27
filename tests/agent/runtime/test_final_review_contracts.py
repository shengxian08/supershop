import json
from typing import Literal
from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
)
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import (
    AgentRunFailure,
    AgentRunSuccess,
    AgentRuntimeOptions,
)
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    build_openai_responses_request,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext, ToolSuccess
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry


async def allowed(context: ToolContext) -> bool:
    return True


def executor() -> ToolExecutor:
    return ToolExecutor(ToolRegistry(), ToolExecutorOptions(1, 4096), task_authorizer=allowed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,strategy",
    [
        ("shopping", "single"),
        ("aftersales", "single"),
        ("merchant_ops", "single"),
        ("merchant_ops", "multi"),
    ],
)
async def test_explicit_tasks_are_accepted_by_actual_responses_serializer(
    mode: TaskMode, strategy: Literal["single", "multi"]
) -> None:
    requests: list[ModelRequest] = []

    class Provider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            build_openai_responses_request(
                request, model="synthetic-review", max_output_tokens=4096
            )
            requests.append(request)
            return ModelAnswer(content='{"outcome":"unknown","content":"需要当前事实"}')

    runtime = AgentRuntime(
        model_provider=Provider(),
        context_builder=ContextBuilder(),
        tool_executor=executor(),
        options=AgentRuntimeOptions(4, 2, 10, 2, 4096, merchant_strategy=strategy),
    )
    result = await runtime.run(
        run_id=uuid4(),
        user_message="公开合成任务",
        task_mode=mode,
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4(), "review-subject")),
    )
    assert isinstance(result, AgentRunSuccess), result
    assert len(requests) == (3 if strategy == "multi" else 1)
    assert all(isinstance(request.messages[0], SystemMessage) for request in requests)


def test_child_observations_are_data_not_forged_parent_provider_continuations() -> None:
    child = AgentRunState(
        run_id=uuid4(), user_message="核对", task_mode="merchant_ops", specialist="FACT_CHECKER"
    )
    child.record_tool_call(
        ModelToolCall(
            request=ToolCallRequest(
                tool_call_id="child-original", name="get_managed_product", arguments={}
            )
        ),
        "one",
        read_only=True,
    )
    child.record_tool_result(
        ToolSuccess(
            tool_call_id="child-original",
            tool_name="get_managed_product",
            output={"product_id": "public-A", "name": "合成商品"},
        )
    )
    parent = AgentRunState(run_id=child.run_id, user_message="准备内容", task_mode="merchant_ops")
    parent.inherit_observations(child)
    request = ContextBuilder().build(parent, ())
    assert "fact_checker:child-original" in request.model_dump_json()
    payload = build_openai_responses_request(
        request, model="synthetic-review", max_output_tokens=4096
    )
    items = payload["input"]
    assert isinstance(items, list)
    assert all(isinstance(item, dict) and item.get("type") != "function_call" for item in items)


@pytest.mark.asyncio
async def test_merchant_revoked_while_model_waits_cannot_return_private_facts() -> None:
    active = True

    async def authorize(context: ToolContext) -> bool:
        return active

    class Provider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            nonlocal active
            active = False
            return ModelAnswer(
                content=json.dumps(
                    {"outcome": "answer", "content": "private-sentinel", "facts": []}
                )
            )

    runtime = AgentRuntime(
        model_provider=Provider(),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(
            ToolRegistry(), ToolExecutorOptions(1, 4096), task_authorizer=authorize
        ),
        options=AgentRuntimeOptions(4, 2, 10, 2, 4096),
    )
    result = await runtime.run(
        run_id=uuid4(),
        user_message="merchant private facts",
        task_mode="merchant_ops",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4(), "review-subject")),
    )
    assert isinstance(result, AgentRunFailure)
    assert result.error.code == "TASK_ACCESS_DENIED"
    assert "private-sentinel" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_actual_usage_over_parent_budget_stops_even_for_short_answer() -> None:
    class Provider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            return ModelAnswer(
                content="短答案", usage=ModelUsage(input_tokens=100, output_tokens=20000)
            )

    runtime = AgentRuntime(
        model_provider=Provider(),
        context_builder=ContextBuilder(),
        tool_executor=executor(),
        options=AgentRuntimeOptions(4, 2, 10, 2, 4096, max_reserved_tokens=10000),
    )
    result = await runtime.run(
        run_id=uuid4(),
        user_message="public",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4(), "review-subject")),
    )
    assert isinstance(result, AgentRunFailure)
    assert result.usage is not None and result.usage.output_tokens == 20000


def test_bootstrap_reserves_actual_provider_output_cap() -> None:
    from ecommerce_agent.bootstrap import _runtime_options
    from ecommerce_agent.core.settings import Settings

    options = _runtime_options(
        Settings(openai_max_output_tokens=20000, agent_max_answer_bytes=4096)
    )
    assert getattr(options, "model_output_reserve", None) == 20000
