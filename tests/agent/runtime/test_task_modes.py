from uuid import uuid4

import pytest

from ecommerce_agent.agent.application.persistent import _request_fingerprint
from ecommerce_agent.agent.models.contracts import ModelRequest, ModelResponse
from ecommerce_agent.api.schemas.agent_chat import AgentChatRequest
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext, ToolFailure
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool


def test_task_mode_is_part_of_request_identity_but_legacy_digest_stays_compatible() -> None:
    legacy = _request_fingerprint("hello", None, None)
    assert _request_fingerprint("hello", None, None, None) == legacy
    assert _request_fingerprint("hello", None, None, "shopping") != legacy
    assert _request_fingerprint("hello", None, None, "aftersales") != _request_fingerprint(
        "hello", None, None, "shopping"
    )
    assert AgentChatRequest(message="hello", task_mode="shopping").task_mode == "shopping"


@pytest.mark.asyncio
async def test_executor_filters_task_tools_and_rechecks_merchant_authority() -> None:
    calls: list[ActorContext] = []

    async def authorize(context: ToolContext) -> bool:
        calls.append(context.actor)
        return len(calls) == 1

    shopping = StubTool("search_products_filtered")
    merchant = StubTool("get_managed_product")
    executor = ToolExecutor(
        ToolRegistry((shopping, merchant)), ToolExecutorOptions(1, 4096), task_authorizer=authorize
    )
    actor = ActorContext(uuid4(), uuid4(), subject="verified-subject")
    shop_context = ToolContext(actor=actor, task_mode="shopping")
    merchant_context = ToolContext(actor=actor, task_mode="merchant_ops")
    assert {d.name for d in executor.definitions(shop_context)} == {"search_products_filtered"}
    denied = await executor.execute(
        ToolCallRequest(tool_call_id="a", name="get_managed_product", arguments={}), shop_context
    )
    assert isinstance(denied, ToolFailure)
    assert not merchant.calls
    request = ToolCallRequest(tool_call_id="b", name="get_managed_product", arguments={})
    await executor.execute(request, merchant_context)
    revoked = await executor.execute(request, merchant_context)
    assert isinstance(revoked, ToolFailure) and revoked.error.code == "TASK_ACCESS_DENIED"
    assert len(merchant.calls) == 1


@pytest.mark.asyncio
async def test_untrusted_merchant_mode_never_sends_history_to_model() -> None:
    from ecommerce_agent.agent.runtime.context import ContextBuilder
    from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
    from ecommerce_agent.agent.runtime.runtime import AgentRuntime

    class Provider:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            pytest.fail("Revoked roles must stop before a model invocation")

    runtime = AgentRuntime(
        model_provider=Provider(),
        context_builder=ContextBuilder(),
        tool_executor=ToolExecutor(ToolRegistry(), ToolExecutorOptions(1, 4096)),
        options=AgentRuntimeOptions(4, 4, 10, 2, 4096),
    )
    result = await runtime.run(
        run_id=uuid4(),
        user_message="更新商品",
        task_mode="merchant_ops",
        tool_context=ToolContext(actor=ActorContext(uuid4(), uuid4(), subject="verified")),
    )
    assert result.status == "error" and result.error.code == "TASK_ACCESS_DENIED"
