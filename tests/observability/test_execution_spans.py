from uuid import uuid4

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.observability.telemetry import SpanMetadata, SpanName
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool


@pytest.mark.asyncio
async def test_runtime_and_executor_emit_correlated_payload_free_spans() -> None:
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    secret = "private-prompt-tool-argument-and-answer"
    execution_id, run_id = uuid4(), uuid4()
    tool = StubTool("get_order_status")
    provider = ScriptedModelProvider((
        ModelToolCall(request=ToolCallRequest(
            name="get_order_status", tool_call_id="provider-private-call-id",
            arguments={"order_no": secret},
        )),
        ModelAnswer(content=secret),
    ))
    try:
        executor = ToolExecutor(
            ToolRegistry((tool,)), ToolExecutorOptions(1, 4096),
            telemetry=telemetry, tool_execution_id_factory=lambda: execution_id,
        )
        runtime = AgentRuntime(
            model_provider=provider, context_builder=ContextBuilder(), tool_executor=executor,
            options=AgentRuntimeOptions(3, 1, 5, 2, 32768), telemetry=telemetry,
        )
        with telemetry.span(SpanName.AGENT_RUN, SpanMetadata(run_id=run_id)) as parent:
            result = await runtime.run(
                run_id=run_id, user_message=secret,
                tool_context=ToolContext(ActorContext(uuid4(), uuid4()), parent.trace_id, run_id),
            )
        assert isinstance(result, AgentRunSuccess)
        spans = exporter.get_finished_spans()
        assert [span.name for span in spans] == [
            "model.step", "tool.execution", "model.step", "agent.run",
        ]
        assert spans[1].attributes is not None
        assert spans[1].attributes["tool_execution_id"] == str(execution_id)
        assert all(span.attributes is not None and span.attributes["run_id"] == str(run_id)
                   for span in spans)
        assert all(span.context is not None and span.context.trace_id == parent.trace_id.int
                   for span in spans)
        assert secret not in str([span.attributes for span in spans])
        assert "provider-private-call-id" not in str([span.attributes for span in spans])
        output = telemetry.render_metrics().decode()
        assert 'model_calls_total{status="ok"} 2.0' in output
        assert 'tool_calls_total{status="ok",tool_name="get_order_status"} 1.0' in output
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_unavailable_tool_and_exhausted_provider_report_finite_failures() -> None:
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    try:
        executor = ToolExecutor(ToolRegistry(), ToolExecutorOptions(1, 4096), telemetry=telemetry)
        context = ToolContext(ActorContext(uuid4(), uuid4()), uuid4(), uuid4())
        await executor.execute(
            ToolCallRequest(name="private_unknown_name", tool_call_id="one"), context,
        )
        runtime = AgentRuntime(
            model_provider=ScriptedModelProvider(()), context_builder=ContextBuilder(),
            tool_executor=executor, options=AgentRuntimeOptions(3, 1, 5, 2, 32768),
            telemetry=telemetry,
        )
        await runtime.run(run_id=uuid4(), user_message="private", tool_context=context)
        spans = exporter.get_finished_spans()
        assert spans[0].attributes is not None
        assert spans[0].attributes["failure_category"] == "UNKNOWN_TOOL"
        assert spans[1].attributes is not None
        assert spans[1].attributes["failure_category"] == "MODEL_PROVIDER_FAILED"
        output = telemetry.render_metrics().decode()
        assert 'tool_calls_total{status="error",tool_name="unknown"} 1.0' in output
        assert 'model_calls_total{status="error"} 1.0' in output
        assert "private" not in output
    finally:
        await telemetry.aclose()
