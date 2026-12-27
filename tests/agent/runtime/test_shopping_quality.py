# ruff: noqa: RUF001
import asyncio
import copy
import json
from typing import Literal, cast
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
)
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.execution.models import StepEvent
from ecommerce_agent.execution.observer import step_observer
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolError,
    ToolExecutionResult,
    ToolFailure,
)
from ecommerce_agent.tools.executor import ToolExecutor
from tests.agent.runtime.test_connection_evidence_v61 import PRIOR, T2, F, task_of
from tests.agent.runtime.test_runtime import TOOL_CONTEXT
from tests.agent.runtime.test_verified_retention_v59 import OfflineExecutor


async def run_recommendation(
    strategy: Literal['A', 'B', 'C'],
    *,
    reflection: str = '{"advice":"CITE_VERIFIED_FACTS"}',
    retry: ModelAnswer | ModelToolCall | None = None,
    max_steps: int = 6,
    max_reserved_tokens: int = 1_000_000,
    block_reflector: bool = False,
    reflector_started: asyncio.Event | None = None,
    model_timeout: float = 2,
    observe_steps: bool = True,
    initial_read: Literal['normal', 'transient', 'missing'] = 'normal',
) -> tuple[AgentRunSuccess, ScriptedModelProvider, OfflineExecutor, list[StepEvent]]:
    usage = ModelUsage(input_tokens=20, output_tokens=10)
    good = copy.deepcopy(T2)
    good['recommendations'][1]['reason'] = (
        '若办公时需要听音，可以先看这款；公开用途含办公，连接方式还未提供。'
    )
    tool = ModelToolCall(request=ToolCallRequest.model_validate(F['t2_request']), usage=usage)
    bad = ModelAnswer(content=F['t2_answer'], usage=usage)
    frames: list[ModelAnswer | ModelToolCall] = [tool, bad, bad]
    if strategy == 'C':
        frames.append(ModelAnswer(content=reflection, usage=usage))
    frames.append(retry or ModelAnswer(content=json.dumps(good, ensure_ascii=False), usage=usage))

    class BlockingReflector(ScriptedModelProvider):
        async def generate(self, request: ModelRequest) -> ModelResponse:
            response = await super().generate(request)
            if len(self.requests) == 4:
                if reflector_started is not None:
                    reflector_started.set()
                await asyncio.Event().wait()
            return response

    class TransientRead:
        def __init__(self, executor: OfflineExecutor) -> None:
            self._executor = executor
            self.calls = executor.calls

        def definitions(self, context: ToolContext | None = None) -> tuple[ToolDefinition, ...]:
            return self._executor.definitions(context)

        async def task_access_allowed(self, context: ToolContext) -> bool:
            return await self._executor.task_access_allowed(context)

        async def execute(
            self, request: ToolCallRequest, context: ToolContext, *, model_step: int,
        ) -> ToolExecutionResult:
            if self.calls:
                return await self._executor.execute(request, context, model_step=model_step)
            self.calls.append(request)
            return ToolFailure(
                tool_call_id=request.tool_call_id, tool_name=request.name,
                error=ToolError(code='TOOL_TIMEOUT', message='Read temporarily unavailable'),
            )

    output = copy.deepcopy(F['derived_tool_output'])
    message = F['t2_message']
    if initial_read == 'missing':
        message += '重量不超过250克。'
        arguments = copy.deepcopy(F['t2_request']['arguments'])
        arguments['dialogue']['updates']['max_weight_g'] = 250
        arguments['dialogue']['evidence']['max_weight_g'] = '重量不超过250克'
        frames[0] = tool.model_copy(update={'request': ToolCallRequest(
            name=tool.request.name, tool_call_id=tool.request.tool_call_id, arguments=arguments,
        )})
        for item in output['items']:
            item['specifications'].pop('weight_g', None)
    if initial_read == 'transient':
        retry_tool = tool.model_copy(update={
            'request': tool.request.model_copy(update={'tool_call_id': 'transient-read-retry'}),
        })
        grounded = json.dumps(good, ensure_ascii=False).replace(
            tool.request.tool_call_id, retry_tool.request.tool_call_id,
        )
        frames = [tool, retry_tool, ModelAnswer(content=grounded, usage=usage)]
    provider_type = BlockingReflector if block_reflector else ScriptedModelProvider
    provider = provider_type(frames)
    executor = OfflineExecutor(output)
    options = AgentRuntimeOptions(
        max_steps, 5, 10, model_timeout, 20000, shopping_dialogue_v2_enabled=True,
        quality_strategy=strategy, max_reserved_tokens=max_reserved_tokens,
    )
    runtime = AgentRuntime(
        model_provider=provider, context_builder=ContextBuilder('Use only supplied tools.'),
        tool_executor=cast(ToolExecutor, TransientRead(executor)
                           if initial_read == 'transient' else executor), options=options,
    )
    events: list[StepEvent] = []

    async def record(event: StepEvent) -> None:
        events.append(event)

    token = step_observer.set(record if observe_steps else None)
    try:
        result = await runtime.run(
            run_id=UUID(F['t2_run_id']), user_message=message, task_mode='shopping',
            reasoning_effort='high', tool_context=TOOL_CONTEXT,
            previous_recommendation=PRIOR,
            references=project_references(SessionReferences(selected_task='shopping'), PRIOR),
        )
    finally:
        step_observer.reset(token)
    assert isinstance(result, AgentRunSuccess), result
    return result, provider, executor, events


@pytest.mark.asyncio
@pytest.mark.parametrize(('strategy', 'steps'), [('A', 3), ('B', 4), ('C', 5)])
async def test_quality_ablation_preserves_baseline_and_uses_answer_only_retry(
    strategy: Literal['A', 'B', 'C'], steps: int,
) -> None:
    result, provider, executor, events = await run_recommendation(strategy)
    assert result.model_steps == len(provider.requests) == steps
    assert result.tool_calls == len(executor.calls) == 1
    assert result.usage is not None and result.usage.complete
    assert result.usage.input_tokens == steps * 20
    assert task_of(result).answer_origin == ('fallback' if strategy == 'A' else 'grounded')
    if strategy != 'A':
        request = provider.requests[-1]
        assert request.tools == () and request.reasoning_effort == 'high'
        assert isinstance(request.messages[0], SystemMessage)
        assert 'SHOPPING_EVIDENCE_VALIDATION' in request.messages[0].content
        step = next(event for event in reversed(events) if event.kind == 'model')
        assert {field.key: field.value for field in step.display.input}['kind'] == 'quality_retry'
        assert any(field.value == 'quality_recovered' for record in step.display.output
                   for field in record.fields)
    if strategy == 'C':
        reflector = provider.requests[-2]
        wire = reflector.model_dump_json()
        assert reflector.tools == () and F['t2_run_id'] not in wire
        assert F['t2_message'] not in wire and F['t2_request']['tool_call_id'] not in wire
        assert isinstance(request.messages[0], SystemMessage)
        assert 'CITE_VERIFIED_FACTS' in request.messages[0].content


@pytest.mark.asyncio
async def test_invalid_reflection_keeps_verified_baseline_fallback() -> None:
    result, provider, executor, _ = await run_recommendation(
        'C', reflection='{"advice":"UNKNOWN"}',
    )
    assert result.model_steps == len(provider.requests) == 4
    assert result.tool_calls == len(executor.calls) == 1
    assert task_of(result).answer_origin == 'fallback'


@pytest.mark.asyncio
async def test_c_does_not_start_reflector_without_room_for_both_calls() -> None:
    result, provider, _, _ = await run_recommendation('C', max_steps=4)
    assert result.model_steps == len(provider.requests) == 3
    assert task_of(result).answer_origin == 'fallback'


@pytest.mark.asyncio
async def test_c_does_not_start_reflector_without_token_budget_for_both_calls() -> None:
    _, baseline, _, _ = await run_recommendation('A')
    budget = sum(len(request.model_dump_json().encode()) + 4096 for request in baseline.requests)
    result, provider, _, _ = await run_recommendation('C', max_reserved_tokens=budget)
    assert result.model_steps == len(provider.requests) == 3
    assert task_of(result).answer_origin == 'fallback'


@pytest.mark.asyncio
async def test_unexpected_tool_response_never_executes_during_quality_retry() -> None:
    retry = ModelToolCall(request=ToolCallRequest.model_validate(F['t2_request']))
    result, provider, executor, _ = await run_recommendation('B', retry=retry)
    assert result.model_steps == len(provider.requests) == 4
    assert result.tool_calls == len(executor.calls) == 1
    assert task_of(result).answer_origin == 'fallback'


@pytest.mark.asyncio
async def test_quality_retry_works_without_execution_step_observer() -> None:
    result, provider, _, events = await run_recommendation('C', observe_steps=False)
    assert result.model_steps == len(provider.requests) == 5
    assert not events
    assert task_of(result).answer_origin == 'grounded'


@pytest.mark.asyncio
async def test_c_counts_timed_out_reflector_and_preserves_baseline() -> None:
    result, provider, _, events = await run_recommendation(
        'C', block_reflector=True, model_timeout=0.01,
    )
    assert result.model_steps == len(provider.requests) == 4
    assert result.usage is not None and not result.usage.complete
    assert result.usage.model_calls == 4 and result.usage.reported_calls == 3
    assert events[-1].status == 'failed' and events[-1].error == 'timeout'
    assert task_of(result).answer_origin == 'fallback'


@pytest.mark.asyncio
async def test_cancellation_during_reflection_propagates_before_actor() -> None:
    started = asyncio.Event()
    task = asyncio.create_task(run_recommendation(
        'C', block_reflector=True, reflector_started=started,
    ))
    try:
        await asyncio.wait_for(started.wait(), 1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_transient_read_can_retry_within_baseline_and_stays_out_of_reflection() -> None:
    result, provider, executor, events = await run_recommendation('C', initial_read='transient')
    assert len(executor.calls) == result.tool_calls == 2
    assert len(provider.requests) == 3
    tool_results = [event for event in events if event.kind == 'tool' and event.status != 'running']
    assert [(event.status, event.error) for event in tool_results] == [
        ('failed', 'timeout'), ('succeeded', None),
    ]
    assert task_of(result).outcome == 'verified' and task_of(result).answer_origin == 'grounded'


@pytest.mark.asyncio
async def test_unverified_hard_spec_cannot_trigger_reflection() -> None:
    result, provider, _, events = await run_recommendation('C', initial_read='missing')
    assert task_of(result).outcome == 'unknown'
    assert task_of(result).constraints.get('max_weight_g') == 250
    assert not task_of(result).recommendations
    assert len(provider.requests) <= 3
    assert all(field.key != 'kind' for event in events if event.kind == 'model'
               for field in event.display.input)
