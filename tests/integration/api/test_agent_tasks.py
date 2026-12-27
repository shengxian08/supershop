import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    BearerActorResolver,
    StaticActorResolver,
    install_api_dependencies,
)
from ecommerce_agent.bootstrap import _compose_api_dependencies
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.core.readiness import ReadinessProbe
from ecommerce_agent.infrastructure.database.run_proposals import PostgresRunProposals
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.infrastructure.mcp.http import install_task_mcp
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError
from ecommerce_agent.tools.contracts import ToolCallRequest, to_json_object
from ecommerce_agent.tools.executor import ToolExecutorOptions
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_durable_http_admission_preserves_task_mode_and_fingerprint(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    deps = _compose_api_dependencies(
        engine=factory.kw["bind"],
        model_provider=ScriptedModelProvider((ModelAnswer(content="unknown"),)),
        actor_resolver=StaticActorResolver(MANAGER),
        runtime_options=AgentRuntimeOptions(4, 2, 20, 5, 4096),
        tool_options=ToolExecutorOptions(5, 16384),
        readiness_probe=Mock(spec=ReadinessProbe),
        store=store,
    )
    app = create_http_app(app_name="isolated-durable-task-test")
    install_api_dependencies(app, deps)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        request_id = str(uuid4())
        body = {"message": "公开测试任务", "client_request_id": request_id, "task_mode": "shopping"}
        admitted = await client.post("/agent/requests", json=body)
        assert admitted.status_code == 202, admitted.text
        assert deps.persistent_chat_service is not None
        saved = await deps.persistent_chat_service.get_input(MANAGER, UUID(request_id))
        assert saved.task_mode == "shopping"
        changed = await client.post("/agent/requests", json={**body, "task_mode": "aftersales"})
        assert changed.status_code == 409


async def test_http_aftersale_task_policy_proposal_confirmation_and_replay(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    provider = ScriptedModelProvider(
        (
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="prepare",
                    name="prepare_aftersales_request",
                    arguments=to_json_object(
                        {
                            "order_id": str(order.order_id),
                            "reason": "公开测试损坏",
                            "policy_ids": [],
                        }
                    ),
                )
            ),
            ModelAnswer(content="已退款到账"),
        )
    )
    store = PostgresSessionStore(factory, run_timeout_seconds=30)
    deps = _compose_api_dependencies(
        engine=factory.kw["bind"],
        model_provider=provider,
        actor_resolver=StaticActorResolver(MANAGER),
        runtime_options=AgentRuntimeOptions(4, 2, 20, 5, 4096),
        tool_options=ToolExecutorOptions(5, 16384),
        readiness_probe=Mock(spec=ReadinessProbe),
        store=store,
        enable_catalog_proposals=True,
    )
    deps = replace(deps, run_proposals=PostgresRunProposals(factory))
    assert deps.agent_aftersales is not None
    deps.agent_aftersales.configure_provider(PROVIDER)
    app = create_http_app(app_name="isolated-agent-test")
    install_api_dependencies(app, deps)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        policy = await client.post(
            "/commerce/agent/policies",
            json={
                "policy_key": "returns",
                "title": "公开验收政策",
                "source": "merchant:fixture",
                "text": "整单申请由人工审核、已发货先退货验收。",
                "effective_from": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
            },
        )
        assert policy.status_code == 201
        request_id = str(uuid4())
        body = {
            "message": "为这笔订单准备售后申请",
            "client_request_id": request_id,
            "task_mode": "aftersales",
        }
        response = await client.post("/agent/chat", json=body)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["presentation"]["blocks"][-1]["data"]["outcome"] == "needs_confirmation"
        assert "已退款到账" not in result["answer"]
        links = (await client.get(f"/commerce/agent-runs/{result['run_id']}/proposals")).json()
        assert links["items"][0]["kind"] == "aftersale"
        id_ = links["items"][0]["proposal_id"]
        steps = (await client.get(f"/commerce/agent-runs/{result['run_id']}/steps")).json()
        proposed_step = next(item for item in steps["items"] if item["kind"] == "tool")
        assert proposed_step["tool_name"] == "prepare_aftersales_request"
        assert proposed_step["display"]["proposal"] == {"kind": "aftersale", "proposal_id": id_}
        path = "/commerce/agent/aftersale-proposals/" + id_
        saved = (await client.get(path)).json()
        assert saved["status"] == "pending" and saved["result"] is None
        wrong = await client.post(
            path + "/confirm", json={"digest": "0" * 64, "expected_version": 1}
        )
        assert wrong.status_code == 409
        confirmed = await client.post(
            path + "/confirm", json={"digest": saved["digest"], "expected_version": 1}
        )
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["status"] == "confirmed"
        replay = await client.post(
            path + "/confirm", json={"digest": saved["digest"], "expected_version": 1}
        )
        assert replay.json() == confirmed.json()
        chat_replay = await client.post("/agent/chat", json=body)
        assert chat_replay.json()["replayed"]
        assert (
            await client.post("/agent/chat", json={**body, "task_mode": "shopping"})
        ).status_code == 409


class _VerifiedToken:
    async def verify(self, token: str) -> ActorContext:
        if token != "isolated-mcp-token":
            raise AuthenticationError()
        return MANAGER


async def test_http_mcp_discovery_and_calls_use_current_trusted_actor(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    deps = _compose_api_dependencies(
        engine=factory.kw["bind"],
        model_provider=ScriptedModelProvider(()),
        actor_resolver=BearerActorResolver(_VerifiedToken()),
        runtime_options=AgentRuntimeOptions(2, 1, 10, 3, 4096),
        tool_options=ToolExecutorOptions(5, 16384),
        readiness_probe=Mock(spec=ReadinessProbe),
        enable_catalog_proposals=True,
    )
    app = create_http_app(app_name="isolated-mcp-test")
    install_api_dependencies(app, deps)
    install_task_mcp(app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
            headers={"Accept": "application/json, text/event-stream"},
        ) as client,
    ):
        path = "/agent-mcp/shopping/mcp"
        unauthorized = await client.post(
            path, json={"jsonrpc": "2.0", "id": 0, "method": "tools/list"}
        )
        assert unauthorized.status_code == 401
        client.headers["Authorization"] = "Bearer isolated-mcp-token"
        discovery = await client.post(
            path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert discovery.status_code == 200, discovery.text
        names = {t["name"] for t in discovery.json()["result"]["tools"]}
        assert "search_products_filtered" in names and "portfolio_buy_now" not in names
        query = await client.post(
            path,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "search_products_filtered", "arguments": {}},
            },
        )
        assert query.status_code == 200, query.text
        assert query.json()["result"]["structuredContent"]["status"] == "success"
        deny = await client.post(
            path,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "portfolio_buy_now", "arguments": {}},
            },
        )
        assert deny.json()["result"]["isError"]
        assert "model" not in json.dumps(query.json()).lower()
