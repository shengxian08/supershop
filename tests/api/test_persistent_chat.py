from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.models import FailureCategory
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.agent.application.test_persistent_service import RecordingRunner, RecordingStore
from tests.agent.runtime.test_runtime import ProposalStubTool, runtime
from tests.api.test_app import AlwaysReadyProbe, OutcomeRunner, app_for


@pytest.mark.asyncio
async def test_persistent_merchant_denial_is_403_before_any_model_or_tool_call() -> None:
    async def denied(context: ToolContext) -> bool:
        return False

    store = RecordingStore()
    runner = AgentRuntime(
        model_provider=ScriptedModelProvider(()),
        context_builder=ContextBuilder("Do not change access rights."),
        tool_executor=ToolExecutor(
            ToolRegistry(()), ToolExecutorOptions(1, 4096), task_authorizer=denied
        ),
        options=AgentRuntimeOptions(8, 4, 30, 10, 32768),
    )
    actor = ActorContext(uuid4(), uuid4(), "verified-customer")
    app = create_http_app(app_name="merchant-denial-contract")
    install_api_dependencies(app, ApiDependencies(
        AgentChatService(runner), StaticActorResolver(actor), AlwaysReadyProbe(),
        persistent_chat_service=PersistentAgentChatService(runner, store),
    ))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/agent/chat", json={
            "message": "把价格改成1元", "task_mode": "merchant_ops",
            "client_request_id": str(uuid4()),
        })
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "TASK_ACCESS_DENIED"
    assert response.json()["error"]["retryable"] is False
    assert response.json()["model_steps"] == response.json()["tool_calls"] == 0
    assert store.finishes[-1].failure_category is FailureCategory.TASK_ACCESS_DENIED


@pytest.mark.asyncio
async def test_pending_proposal_answer_is_safe_in_http_response_and_saved_run() -> None:
    store = RecordingStore()
    tool = ProposalStubTool("propose_cart_change")
    provider = ScriptedModelProvider((
        ModelToolCall(request=ToolCallRequest(
            tool_call_id="proposal-1", name="propose_cart_change", arguments={},
        )),
        ModelAnswer(content="购物车已经修改。"),
    ))
    runner = runtime(provider, tool)
    app = create_http_app(app_name="proposal-answer-contract")
    actor = ActorContext(uuid4(), uuid4(), "verified-subject")
    install_api_dependencies(app, ApiDependencies(
        AgentChatService(runner), StaticActorResolver(actor), AlwaysReadyProbe(),
        persistent_chat_service=PersistentAgentChatService(runner, store),
    ))

    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/agent/chat", json={
            "message": "准备购物车提案", "client_request_id": str(uuid4()),
        })

    assert response.status_code == 200
    expected = "本次运行创建了提案。实际执行结果请以提案面板当前状态为准。"
    assert response.json()["answer"] == expected
    assert store.finishes[-1].assistant_text == expected
    assert tool.calls[0][0].actor == actor


@pytest.mark.asyncio
async def test_chat_exposes_durable_ids_and_safe_bounded_read_contracts() -> None:
    store = RecordingStore()
    runner = RecordingRunner(store)
    app = create_http_app(app_name="persistent-contract")
    actor = ActorContext(uuid4(), uuid4(), "verified-subject")
    install_api_dependencies(
        app,
        ApiDependencies(
            AgentChatService(runner),
            StaticActorResolver(actor),
            AlwaysReadyProbe(),
            persistent_chat_service=PersistentAgentChatService(runner, store),
        ),
    )
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        request_id = uuid4()
        response = await client.post(
            "/agent/chat",
            json={
                "message": "问题",
                "client_request_id": str(request_id),
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["answer"] == "最终回答"
        assert body["trace_id"] == response.headers["x-trace-id"]
        assert response.headers["cache-control"] == "no-store"
        assert body["session_id"] and body["run_id"]
        assert store.begins[0].client_request_id == request_id
        detail = await client.get(f"/agent/sessions/{body['session_id']}")
        assert detail.status_code == 200
        assert detail.json()["messages"] == [
            {"role": "user", "content": "以前的问题"},
            {"role": "assistant", "content": "以前的回答"},
        ]
        assert detail.json()["history_truncated"] is False
        runs = await client.get(f"/agent/sessions/{body['session_id']}/runs")
        assert runs.status_code == 200
        assert runs.json()["runs"][0]["run_id"] == body["run_id"]
        assert "request_fingerprint" not in runs.text
        assert "actor_subject" not in runs.text
        invalid_page = await client.get(f"/agent/sessions/{body['session_id']}/runs?limit=51")
        assert invalid_page.status_code == 422


@pytest.mark.asyncio
async def test_development_without_persistence_explicitly_rejects_session_options() -> None:
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=uuid4(), answer="ok", model_steps=1, tool_calls=0)
    )
    async with AsyncClient(
        transport=ASGITransport(app_for(runner)), base_url="http://test"
    ) as client:
        response = await client.post(
            "/agent/chat",
            json={
                "message": "question",
                "session_id": str(uuid4()),
            },
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "INVALID_REQUEST"
        assert runner.calls == []


@pytest.mark.asyncio
async def test_persistent_options_keep_identity_fields_forbidden() -> None:
    runner = OutcomeRunner(
        AgentRunSuccess(run_id=uuid4(), answer="ok", model_steps=1, tool_calls=0)
    )
    async with AsyncClient(
        transport=ASGITransport(app_for(runner)), base_url="http://test"
    ) as client:
        response = await client.post(
            "/agent/chat",
            json={
                "message": "question",
                "session_id": str(uuid4()),
                "subject": "injected",
                "tenant_id": str(uuid4()),
            },
        )
        assert response.status_code == 422
        assert runner.calls == []
