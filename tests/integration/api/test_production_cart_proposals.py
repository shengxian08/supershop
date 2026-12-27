import json
from datetime import timedelta
from io import StringIO
from typing import cast
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.cart_proposals import CartProposalInput
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.cart_proposal_models import CartProposalRow
from ecommerce_agent.infrastructure.database.cart_proposals import PostgresCartProposalRepository
from ecommerce_agent.security.actor import ActorContext
from tests.integration.api.test_production_dispatch_proposals import call
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    answer_response,
    app_lifespan,
    install_remote_stubs,
    production_logs,  # noqa: F401 -- expose the shared fixture in this module
)
from tests.integration.commerce.test_purchasing import stocked
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_clear_expired_http_uses_authenticated_owner_and_never_calls_model(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    purchasing, product = await stocked(factory, service)
    actor = ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "clear-expired-buyer")
    repo, who = PostgresCartProposalRepository(factory), scope(actor)
    old = await repo.propose(who, uuid4(), uuid4(), CartProposalInput(
        product_id=product, quantity=2,
    ))
    active = await repo.propose(who, uuid4(), uuid4(), old.input)
    async with factory.begin() as session:
        clock = await session.scalar(select(func.clock_timestamp()))
        assert clock is not None
        cutoff = clock - timedelta(hours=1)
        await session.execute(update(CartProposalRow).where(
            CartProposalRow.id == old.proposal_id,
        ).values(created_at=cutoff - timedelta(minutes=15), expires_at=cutoff))
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test",
        headers=harness.headers(tenant_id=actor.tenant_id, customer_id=actor.customer_id,
                                subject=actor.subject),
    ) as client:
        path = "/commerce/cart-proposals/clear-expired"
        invalid = await client.post(path, json={"customer_id": str(actor.customer_id)})
        assert invalid.status_code == 422
        foreign = await client.post(path, json={}, headers=harness.headers(
            tenant_id=actor.tenant_id, customer_id=actor.customer_id, subject="other",
        ))
        assert foreign.status_code == 200 and foreign.json() == {"cleared_count": 0}
        summary = await client.get("/commerce/cart-proposals/expired-summary")
        assert summary.status_code == 200
        assert summary.json()["expired_count"] == 1
        assert summary.headers["cache-control"] == "no-store"
        cleared = await client.post(path, json={"expired_before": summary.json()["cutoff"]})
        assert cleared.status_code == 200 and cleared.json() == {"cleared_count": 1}
        assert cleared.headers["cache-control"] == "no-store"
        assert (await client.post(path, json={})).json() == {"cleared_count": 0}
        remaining = (await client.get("/commerce/cart-proposals")).json()["items"]
        assert [p["proposal_id"] for p in remaining] == [str(active.proposal_id)]
    assert harness.model_inputs == []
    assert await repo.get(who, active.proposal_id) == active
    assert not (await purchasing.cart(who)).items


async def test_customer_agent_proposes_explicit_http_confirms_and_restart_replays(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> None:
    log_output = cast(StringIO, request.getfixturevalue("production_logs"))
    purchasing, product = await stocked(factory, service)
    actor = ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "cart-buyer")
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(tenant_id=actor.tenant_id, customer_id=actor.customer_id,
                              subject=actor.subject)
    harness.responses.extend([
        call("propose_cart_change", {"product_id": str(product), "quantity": 2}, 1),
        answer_response("购物车修改方案已准备。请在页面核对并确认。"),
    ])
    app = harness.app()
    async with app_lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test", headers=headers,
    ) as client:
        chat = await client.post("/agent/chat", json={
            "client_request_id": str(uuid4()),
            "message": "PRIVATE_CART_CHANGE 准备将这件商品的购物车数量设为2件的提案。",
        })
        assert chat.status_code == 200, chat.text
        run = chat.json()["run_id"]
        page = await client.get(f"/commerce/agent-runs/{run}/proposals")
        assert page.status_code == 200, page.text
        assert page.json()["access_role"] is None and len(page.json()["items"]) == 1
        ref = page.json()["items"][0]
        assert ref["kind"] == "cart" and ref["status"] == "pending"
        path = "/commerce/cart-proposals/" + ref["proposal_id"]
        p = (await client.get(path)).json()
        assert p["snapshot"]["before_quantity"] == 0 and p["input"]["quantity"] == 2
        assert not (await purchasing.cart(scope(actor))).items
        steps = await client.get(f"/commerce/agent-runs/{run}/steps")
        step = steps.json()["items"][1]
        assert step["tool_name"] == "propose_cart_change"
        assert step["display"]["proposal"] == {"kind": "cart", "proposal_id": p["proposal_id"]}
        assert {f["key"]: f["value"] for f in step["display"]["input"]} == {
            "product_id": str(product), "quantity": 2,
        }
        assert "quote_digest" not in json.dumps(harness.model_inputs)
        tools = harness.model_inputs[0]["tools"]
        assert isinstance(tools, list)
        assert not any("confirm" in t["name"] or "checkout" in t["name"] for t in tools)
        denied = await client.post(path + "/confirm", json={"digest": p["digest"]},
                                  headers=harness.headers(tenant_id=actor.tenant_id,
                                                          customer_id=actor.customer_id,
                                                          subject="other"))
        assert denied.status_code == 404
        invalid = await client.post(path + "/confirm", json={
            "digest": p["digest"], "quantity": 99, "private": "PRIVATE_UNREVIEWED",
        })
        assert invalid.status_code == 422 and "PRIVATE_UNREVIEWED" not in invalid.text
        result = await client.post(path + "/confirm", json={"digest": p["digest"]})
        assert result.status_code == 200, result.text
        applied = result.json()
        assert applied["status"] == "applied" and applied["result"]["quantity"] == 2
        assert (await purchasing.cart(scope(actor))).version == 1
    restarted = harness.app()
    async with app_lifespan(restarted), httpx.AsyncClient(
        transport=httpx.ASGITransport(restarted), base_url="https://test", headers=headers,
    ) as client:
        replay = await client.post(path + "/confirm", json={"digest": p["digest"]})
        assert replay.status_code == 200 and replay.json() == applied
        assert (await client.get(path)).json() == applied
        assert (await purchasing.cart(scope(actor))).version == 1
        refs = (await client.get(f"/commerce/agent-runs/{run}/proposals")).json()
        assert refs["items"][0]["status"] == "applied"
    logs = log_output.getvalue()
    assert logs and "PRIVATE_CART_CHANGE" not in logs and "PRIVATE_UNREVIEWED" not in logs
