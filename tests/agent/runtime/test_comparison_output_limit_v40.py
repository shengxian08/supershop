"""Reported output truncation can yield bounded factual fallback, never fabricated reasoning."""
# ruff: noqa: RUF001
import copy
import json
from dataclasses import replace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelToolCall,
    UserMessage,
)
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.agent.runtime.contracts import AgentRunFailure, AgentRunSuccess
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesModelProviderError,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OpenAIResponsesProtocolError,
    parse_openai_responses_response,
)
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import JsonValue as ToolJsonValue
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    to_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.runtime.test_format_regeneration_runtime import (
    FIRST_USAGE,
    SECOND_USAGE,
    _expected_usage,
    _SequenceProvider,
)
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_user_sources_and_measurements_v40 import FIXTURE
from tests.infrastructure.models.test_openai_responses import CountingStream, _options

CASE = FIXTURE['comparison']
THIRD_USAGE = ModelUsage(input_tokens=31, output_tokens=17)


def incomplete(reason: str = 'max_output_tokens') -> dict[str, Any]:
    # Synthetic public-shape response. No actual partial/private provider text.
    return {'object': 'response', 'status': 'incomplete',
        'incomplete_details': {'reason': reason}, 'output': [{
            'type': 'message', 'id': 'synthetic_limit', 'role': 'assistant',
            'status': 'incomplete', 'content': [{'type': 'output_text', 'text': '{synthetic'}],
        }], 'usage': {'input_tokens': 31, 'output_tokens': 17, 'total_tokens': 48}}


@pytest.mark.parametrize(('reason', 'expected'), [
    ('max_output_tokens', True), ('content_filter', False), ('unknown', False),
])
def test_only_the_explicit_provider_output_limit_shape_sets_the_technical_flag(
    reason: str, expected: bool,
) -> None:
    with pytest.raises(OpenAIResponsesProtocolError) as captured:
        parse_openai_responses_response(to_json_object(incomplete(reason)))
    assert getattr(captured.value, 'output_limit_reached', False) is expected
    assert 'synthetic' not in str(captured.value)


@pytest.mark.asyncio
async def test_actual_adapter_preserves_the_limit_flag_usage_and_existing_request_controls(
) -> None:
    wires = []

    def respond(request: httpx.Request) -> httpx.Response:
        wires.append(json.loads(request.content))
        return httpx.Response(200, stream=CountingStream(json.dumps(incomplete()).encode()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=_options(
            endpoint='https://api.deepseek.com/responses', model='deepseek-flash',
            max_output_tokens=4096))
        with pytest.raises(OpenAIResponsesModelProviderError) as captured:
            await provider.generate(ModelRequest(messages=(UserMessage(content='比较。'),),
                                                  reasoning_effort='high'))
    assert getattr(captured.value, 'output_limit_reached', False) is True
    assert captured.value.usage == THIRD_USAGE and len(wires) == 1
    assert wires[0]['reasoning'] == {'effort': 'high'} and wires[0]['max_output_tokens'] == 4096
    assert wires[0]['tool_choice'] == 'none'


def limit_error(
    *, usage: ModelUsage | None = THIRD_USAGE, retryable: bool = False,
) -> ModelProviderError:
    error = ModelProviderError(retryable=retryable, usage=usage)
    # Simulate the new technical marker before its implementation; runtime must
    # respond to the marker, not exception text or synthetic partial content.
    error.output_limit_reached = True
    return error


async def run_comparison(
    *outcomes: ModelAnswer | ModelProviderError, enabled: bool = True,
    revoke_after_model: int | None = None,
) -> tuple[Any, _SequenceProvider, StubTool]:
    proposed = copy.deepcopy(CASE['request'])
    proposed['arguments']['dialogue'] = {'intent': 'compare', 'updates': {}, 'evidence': {}}
    call = ModelToolCall(request=ToolCallRequest.model_validate(proposed), usage=FIRST_USAGE)
    output = copy.deepcopy(CASE['observed_reconstructed']['output'])
    output['observed_at'] = CASE['runtime_observed_at']
    tool = StubTool('compare_products', output=cast(dict[str, ToolJsonValue], output))
    provider = _SequenceProvider(call, *outcomes)
    agent = runtime(provider, tool)
    # Use the application's existing answer limit, not the generic 4KB test cap.
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=enabled,
                             max_answer_bytes=32_768)

    async def authorize(context: ToolContext) -> bool:
        return revoke_after_model is None or len(provider.requests) < revoke_after_model

    class ScopedExecutor(ToolExecutor):
        async def task_access_allowed(self, context: ToolContext) -> bool:
            return await authorize(context)

    agent._tool_executor = ScopedExecutor(ToolRegistry((tool,)), ToolExecutorOptions(0.5, 65_536))
    selected = call.request.arguments['product_ids']
    assert isinstance(selected, tuple)
    identities = tuple(UUID(str(value)) for value in selected)
    result = await agent.run(run_id=RUN_ID, user_message=CASE['message'], task_mode='shopping',
        tool_context=TOOL_CONTEXT, reasoning_effort='high',
        references=SessionReferences(candidate_product_ids=identities))
    return result, provider, tool


@pytest.mark.asyncio
@pytest.mark.parametrize('first_failure', ['bad_answer', 'limit'])
async def test_exhausted_single_correction_saves_only_fresh_comparison_facts(
    first_failure: str,
) -> None:
    first = (ModelAnswer(content='{"comparison":', usage=SECOND_USAGE)
             if first_failure == 'bad_answer' else limit_error(usage=SECOND_USAGE))
    result, provider, tool = await run_comparison(first, limit_error())
    assert isinstance(result, AgentRunSuccess), result
    assert result.model_steps == 3 and result.tool_calls == 1 and len(provider.requests) == 3
    assert len(tool.calls) == 1 and result.usage == _expected_usage(
        FIRST_USAGE, SECOND_USAGE, THIRD_USAGE)
    assert result.presentation is not None
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.answer_origin == 'fallback' and task.comparison_details is None
    assert task.issues and '尚不能完整说明取舍' in result.answer
    assert all(item['name'].replace('（合成样品）', '') in result.answer
               for item in CASE['observed_reconstructed']['output']['items'])
    assert not task.recommendations
    assert task.facts and all(fact.tool_call_id == CASE['request']['tool_call_id']
                              for fact in task.facts)


@pytest.mark.asyncio
async def test_first_limit_can_use_the_existing_one_correction_then_return_model_comparison(
) -> None:
    result, provider, tool = await run_comparison(
        limit_error(usage=SECOND_USAGE), ModelAnswer(content=CASE['content'], usage=THIRD_USAGE))
    assert isinstance(result, AgentRunSuccess), result
    assert result.presentation is not None and len(provider.requests) == 3 and len(tool.calls) == 1
    task = next(block.data for block in result.presentation.blocks
                if isinstance(block, TaskOutcomeBlock))
    assert task.comparison_details is not None and not task.issues


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['ordinary_error', 'unknown_usage', 'retryable', 'flag_off'])
async def test_unrelated_or_unobservable_failures_do_not_claim_a_factual_recovery(
    case: str,
) -> None:
    error = (ModelProviderError(retryable=False, usage=THIRD_USAGE) if case == 'ordinary_error'
             else limit_error(usage=None if case == 'unknown_usage' else THIRD_USAGE,
                              retryable=case == 'retryable'))
    result, provider, tool = await run_comparison(error, enabled=case != 'flag_off')
    assert isinstance(result, AgentRunFailure), result
    assert len(provider.requests) == 2 and len(tool.calls) == 1


@pytest.mark.asyncio
async def test_current_access_is_rechecked_before_returning_a_factual_fallback() -> None:
    result, provider, _ = await run_comparison(
        ModelAnswer(content='{"comparison":', usage=SECOND_USAGE), limit_error(),
        revoke_after_model=3)
    assert isinstance(result, AgentRunFailure) and result.error.code == 'TASK_ACCESS_DENIED'
    assert len(provider.requests) == 3


@pytest.mark.asyncio
async def test_output_limit_before_any_actual_comparison_does_not_recover() -> None:
    provider = _SequenceProvider(limit_error())
    agent = runtime(provider)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(run_id=RUN_ID, user_message='比较商品。', task_mode='shopping',
                             tool_context=TOOL_CONTEXT)
    assert isinstance(result, AgentRunFailure) and result.tool_calls == 0
    assert len(provider.requests) == 1


@pytest.mark.parametrize('bad_flag', [1, 'true'])
def test_new_error_flag_is_a_strict_boolean(bad_flag: Any) -> None:
    with pytest.raises(TypeError, match='output_limit_reached'):
        ModelProviderError(retryable=False, output_limit_reached=bad_flag)
    with pytest.raises(TypeError, match='output_limit_reached'):
        OpenAIResponsesProtocolError(output_limit_reached=bad_flag)
