import json
import logging
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    SystemMessage,
    UserMessage,
)
from ecommerce_agent.bootstrap import BootstrapConfigurationError
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.models.openai_responses import (
    DASHSCOPE_BEIJING_ENDPOINT,
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.observability.logging import JsonFormatter
from ecommerce_agent.portfolio.app import create_portfolio_demo_app
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext, ToolFailure
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.infrastructure.models.test_openai_responses import CountingStream


def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("APP_ENV", "portfolio-demo")
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>workspace</title>")
    return Settings(
        environment=AppEnvironment.DEMO,
        demo_static_dir=str(tmp_path),
        portfolio_demo_origin="http://127.0.0.1:8127",
        portfolio_demo_session_key=SecretStr("a" * 64),
        database_url=SecretStr("postgresql+asyncpg://user:pass@localhost/db"),
    )


def test_profile_reports_verified_limits_and_blocks_commerce_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path, monkeypatch)
    monkeypatch.setenv("PORTFOLIO_QUALITY_PROFILE", "true")
    monkeypatch.setenv("PORTFOLIO_QUALITY_STRATEGY", "C")
    client = TestClient(create_portfolio_demo_app(settings=config), base_url="http://127.0.0.1:8127")

    metadata = client.get("/demo/meta").json()
    assert metadata["quality_profile"] is True
    assert metadata["quality_strategy"] == "C"
    assert metadata["quality_policy_version"] == "quality-v1"
    assert metadata["checkout_payment_mode"] == "disabled"
    assert metadata["quality_limits"]["max_reserved_tokens"] == config.agent_max_reserved_tokens
    for method, path in [
        ("POST", "/commerce/agent/aftersale-proposals/unused/confirm"),
        ("POST", "/commerce/agent/policies"),
        ("POST", "/commerce/checkout"),
        ("PUT", "/commerce/products/unused"),
        ("DELETE", "/commerce/products/unused"),
        ("POST", "/agent/chat"),
    ]:
        response = client.request(method, path)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "QUALITY_PROFILE_MUTATION_DISABLED"
    for method, path in [
        ("POST", "/agent/requests"),
        ("POST", f"/agent/requests/{uuid4()}/cancel"),
        ("GET", "/auth/session"),
        ("POST", "/demo/login/customer"),
        ("POST", "/commerce/agent/policies/search"),
    ]:
        assert "QUALITY_PROFILE_MUTATION_DISABLED" not in client.request(method, path).text


def test_nonbaseline_strategy_requires_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path, monkeypatch)
    monkeypatch.setenv("PORTFOLIO_QUALITY_PROFILE", "false")
    monkeypatch.setenv("PORTFOLIO_QUALITY_STRATEGY", "B")
    with pytest.raises(BootstrapConfigurationError):
        create_portfolio_demo_app(settings=config)


@pytest.mark.asyncio
async def test_tool_denial_audit_only_exposes_allowlisted_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="ecommerce_agent.tools.executor")
    executor = ToolExecutor(
        ToolRegistry(), ToolExecutorOptions(timeout_seconds=1, max_result_bytes=1024),
        policy_version="quality-v1",
    )
    run_id = uuid4()
    result = await executor.execute(
        ToolCallRequest(
            tool_call_id="example", name="portfolio_buy_now", arguments={"private": "secret"},
        ),
        ToolContext(actor=PORTFOLIO_CUSTOMER, run_id=run_id, task_mode="shopping"),
    )

    assert isinstance(result, ToolFailure)
    record = next(record for record in caplog.records if record.msg == "agent_policy_denied")
    audit = json.loads(JsonFormatter(production_safe=True).format(record))
    assert audit["policy_version"] == "quality-v1"
    assert audit["reason_code"] == "TASK_ACCESS_DENIED"
    assert audit["run_id"] == str(run_id)
    assert audit["tool_name"] == "portfolio_buy_now"
    assert "secret" not in json.dumps(audit)


@pytest.mark.asyncio
async def test_dashscope_has_fixed_reasoning_and_adapts_structured_response() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == DASHSCOPE_BEIJING_ENDPOINT
        payload = json.loads(request.content)
        assert payload["store"] is False and payload["reasoning"] == {"effort": "none"}
        assert payload["tools"] == [] and payload["tool_choice"] == "none"
        assert "include" not in payload and "enable_thinking" not in payload
        assert payload["text"]["format"]["json_schema"]["schema"]["type"] == "object"
        body = json.dumps({
            "object": "response", "status": "completed",
            "output": [{
                "type": "message", "id": "msg_fixture", "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": '{"status":"ok"}', "annotations": []}],
            }],
            "usage": {"input_tokens": 12, "output_tokens": 6, "total_tokens": 18},
        }).encode()
        return httpx.Response(200, stream=CountingStream(body))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=OpenAIResponsesOptions(
            api_key=SecretStr("fixture-api-key"), endpoint=DASHSCOPE_BEIJING_ENDPOINT,
            model="qwen3.8-flash", max_output_tokens=48, max_response_bytes=8_192,
        ))
        result = await provider.generate(ModelRequest(
            messages=(
                SystemMessage(content="Return a JSON object."), UserMessage(content="Hello."),
            ),
            reasoning_effort="high", output_format="json_schema",
            output_schema={"type": "object", "properties": {"status": {"type": "string"}}},
        ))
    assert isinstance(result, ModelAnswer) and result.content == '{"status":"ok"}'
    assert result.usage is not None and result.usage.output_tokens == 6
def test_quality_proposal_uses_a_fixed_pending_answer() -> None:
    from ecommerce_agent.portfolio.app import _QUALITY_TERMINAL_ANSWERS

    answer = json.loads(_QUALITY_TERMINAL_ANSWERS["prepare_aftersales_request"])
    assert answer["outcome"] == "unknown"
    assert "待确认" in answer["content"]

