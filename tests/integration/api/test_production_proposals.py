from io import StringIO
from uuid import uuid4

import httpx
import pytest

from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    answer_response,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_proposals import create_input
from tests.integration.sessions.test_session_store import seed_owner
from tests.unit.test_proposal_contracts import assert_strict_objects

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
__all__ = ["production_logs"]


async def test_real_model_adapter_proposes_but_only_http_confirmation_changes_catalog(
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch, production_logs: StringIO
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    try:
        await change_catalog_access(
            build_session_factory(engine),
            tenant_id=owner.tenant_id,
            customer_id=owner.customer_id,
            actor_subject=owner.subject,
            role="catalog_manager",
            is_active=True,
            reason="proposal test",
        )
    finally:
        await engine.dispose()
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    harness.responses.extend(
        [
            {
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "id": "fc_propose",
                        "call_id": "call_propose",
                        "name": "propose_catalog_change",
                        "status": "completed",
                        "arguments": create_input().model_dump_json(),
                    }
                ],
            },
            answer_response("已准备商品草稿提案。请在提案面板核对后确认。"),
        ]
    )
    headers = harness.headers(
        tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject=owner.subject
    )
    app = harness.app()
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="https://test", headers=headers
        ) as client,
    ):
        response = await client.post(
            "/agent/chat",
            json={"client_request_id": str(uuid4()), "message": "准备创建新商品草稿提案"},
        )
        assert response.status_code == 200, response.text
        tools = harness.model_inputs[0]["tools"]
        assert isinstance(tools, list)
        for tool in tools:
            assert_strict_objects(tool["parameters"])
        assert any(item["name"] == "propose_catalog_change" for item in tools)
        assert not any("confirm" in item["name"] for item in tools)
        assert (await client.get("/commerce/products")).json()["items"] == []
        proposals = (await client.get("/commerce/proposals")).json()["items"]
        assert len(proposals) == 1 and proposals[0]["status"] == "pending"
        path = "/commerce/proposals/" + proposals[0]["proposal_id"]
        links = await client.get(f"/commerce/agent-runs/{response.json()['run_id']}/proposals")
        assert links.status_code == 200, links.text
        assert links.json()["items"][0]["kind"] == "catalog"
        assert links.json()["items"][0]["proposal_id"] == path.rsplit("/", 1)[1]

        bad = await client.post(path + "/confirm", json={"digest": "0" * 64})
        assert bad.status_code == 409
        assert (
            await client.post(
                path + "/confirm", json={"digest": proposals[0]["digest"], "input": {}}
            )
        ).status_code == 422
        confirmed = await client.post(path + "/confirm", json={"digest": proposals[0]["digest"]})
        assert confirmed.status_code == 200, confirmed.text
        result = confirmed.json()
        assert result["status"] == "applied" and result["result"]["price_minor"] == 12300
        assert len((await client.get("/commerce/products")).json()["items"]) == 1
        assert (
            await client.get(path, headers={"Authorization": "Bearer invalid"})
        ).status_code == 401
        assert (
            await client.post(
                "/commerce/proposals",
                content=b"x" * 32769,
                headers={"Content-Type": "application/json"},
            )
        ).status_code == 413
    restarted = harness.app()
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted), base_url="https://test", headers=headers
        ) as client,
    ):
        replay = await client.post(path + "/confirm", json={"digest": proposals[0]["digest"]})
        assert replay.json() == result
        assert len((await client.get("/commerce/products")).json()["items"]) == 1
    assert len(harness.model_inputs) == 2
    assert response.json()["status"] == "success"
    assert "独立确认" in response.json()["answer"]
    assert response.json()["presentation"]["blocks"][-1]["data"]["outcome"] == "needs_confirmation"
    logs = production_logs.getvalue()
    for private in ["待确认商品", "商品描述", "PROPOSED-SKU", proposals[0]["digest"]]:
        assert private not in logs
