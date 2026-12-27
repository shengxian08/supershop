import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.models.usage import ModelUsage
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, model_call, runtime


@pytest.mark.asyncio
async def test_failed_multicall_run_keeps_partial_actual_usage() -> None:
    first = model_call("call1").model_copy(
        update={"usage": ModelUsage(input_tokens=10, output_tokens=4)}
    )
    second = model_call("call1")
    result = await runtime(ScriptedModelProvider((first, second))).run(
        run_id=RUN_ID, user_message="lookup", tool_context=TOOL_CONTEXT
    )
    assert result.usage is not None
    assert result.usage.input_tokens == 10
    assert result.usage.model_calls == 2
    assert result.usage.reported_calls == 1
    assert result.usage.complete is False


@pytest.mark.asyncio
async def test_success_sums_usage() -> None:
    first = model_call("call1").model_copy(
        update={"usage": ModelUsage(input_tokens=10, output_tokens=4)}
    )
    answer = ModelAnswer(content="done", usage=ModelUsage(input_tokens=20, output_tokens=2))
    result = await runtime(ScriptedModelProvider((first, answer))).run(
        run_id=RUN_ID, user_message="lookup", tool_context=TOOL_CONTEXT
    )
    assert result.usage is not None
    assert result.usage.input_tokens == 30 and result.usage.output_tokens == 6
    assert result.usage.complete is True
