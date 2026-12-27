from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    BearerActorResolver,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.security.actor import ActorContext
from tests.api.test_app import AlwaysReadyProbe, OutcomeRunner, RejectingTokenVerifier


@pytest.mark.asyncio
async def test_http_spans_propagate_only_traceparent_and_expose_bounded_metrics() -> None:
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    app = create_http_app(app_name="production-http-contract", production_safe=True)
    actor = ActorContext(uuid4(), uuid4(), "private-subject")
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=uuid4(), answer="private-answer", model_steps=1, tool_calls=0)
    )
    install_api_dependencies(
        app,
        ApiDependencies(
            AgentChatService(runner),
            StaticActorResolver(actor),
            AlwaysReadyProbe(),
            telemetry=telemetry,
        ),
    )
    parent_trace = uuid4()
    try:
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            response = await client.post(
                "/agent/chat",
                json={"message": "private-prompt"},
                headers={
                    "traceparent": f"00-{parent_trace.hex}-0123456789abcdef-01",
                    "baggage": "private-claim=private-token",
                    "x-trace-id": str(uuid4()),
                },
            )
            assert response.status_code == 200
            assert response.headers["x-trace-id"] == str(parent_trace)
            assert response.headers["cache-control"] == "no-store"
            assert (await client.get("/health/ready")).status_code == 200
            metrics = await client.get("/metrics")
            assert metrics.status_code == 200
            assert "text/plain" in metrics.headers["content-type"]
            assert 'database_readiness_total{status="ok"} 1.0' in metrics.text
            assert "customer_id" not in metrics.text and "session_id" not in metrics.text
        spans = exporter.get_finished_spans()
        assert any(span.name == "readiness.probe" for span in spans)
        assert spans[0].name == "http.request"
        assert spans[0].context is not None and spans[0].context.trace_id == parent_trace.int
        payload = str([span.attributes for span in spans])
        assert "private" not in payload
        assert str(actor.tenant_id) not in payload
        assert str(actor.customer_id) not in payload
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_auth_failure_metric_and_trace_are_recorded_without_token() -> None:
    exporter = InMemorySpanExporter()
    telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
    app = create_http_app(app_name="production-http-auth", production_safe=True)
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=uuid4(), answer="unused", model_steps=1, tool_calls=0)
    )
    install_api_dependencies(
        app,
        ApiDependencies(
            AgentChatService(runner),
            BearerActorResolver(RejectingTokenVerifier()),
            AlwaysReadyProbe(),
            telemetry=telemetry,
        ),
    )
    try:
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            response = await client.post(
                "/agent/chat",
                json={"message": "private"},
                headers={
                    "Authorization": "Bearer private-token",
                },
            )
            assert response.status_code == 401
            assert "auth_failures_total 1.0" in (await client.get("/metrics")).text
        spans = exporter.get_finished_spans()
        assert spans[0].attributes is not None and spans[0].attributes["http_status"] == 401
        assert "private" not in str([span.attributes for span in spans])
    finally:
        await telemetry.aclose()
