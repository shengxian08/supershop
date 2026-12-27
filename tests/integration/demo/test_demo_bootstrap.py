# ruff: noqa: RUF001
"""Real Demo HTTP -> persistent service -> Runtime/four tools -> PostgreSQL proof."""

import asyncio
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.bootstrap import create_demo_app
from ecommerce_agent.core.settings import Settings
from ecommerce_agent.demo.fixtures import (
    DEMO_FOREIGN_PRODUCT,
    DEMO_INACTIVE_PRODUCT,
    DEMO_OTHER_ORDER_NO,
    DEMO_PROMPTS,
    DEMO_TENANT_A,
    DEMO_WIRED_PRODUCT,
)
from ecommerce_agent.demo.seed import seed_demo_tenant
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    AgentSessionRow,
    Base,
    ConversationTurnRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.sessions.models import RunStatus
from tests.integration.api.test_production_sessions import app_lifespan

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_real_demo_four_tools_persist_and_resume_after_application_restart(
    migrated_postgres_url: str, tmp_path: Path,
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>Owned integration assets</html>")
    settings = Settings.model_validate({
        "environment": "demo", "database_url": SecretStr(migrated_postgres_url),
        "demo_static_dir": str(tmp_path),
    })
    engine = create_async_engine(migrated_postgres_url)
    factory = build_session_factory(engine)
    try:
        await seed_demo_tenant(factory, DEMO_TENANT_A)
        app1 = create_demo_app(settings=settings)
        async with app_lifespan(app1), httpx.AsyncClient(
            transport=httpx.ASGITransport(app1), base_url="http://demo",
        ) as client:
            response = await client.post("/agent/chat", json={
                "message": DEMO_PROMPTS[4], "client_request_id": str(uuid4()),
            })
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["model_steps"] == 5 and result["tool_calls"] == 4
            assert "259.00 CNY" in result["answer"]
            assert "299.00 CNY" in result["answer"]
            assert "Demo Express" in result["answer"]
            blocks = result["presentation"]["blocks"]
            assert [block["kind"] for block in blocks] == [
                "product_search", "product_detail", "order_detail", "order_status",
            ]
            assert blocks[1]["data"]["price_minor"] == 29900
            assert blocks[2]["data"]["total_amount_minor"] == 25900
            session_id = result["session_id"]
            run_id = UUID(result["run_id"])
            steps_response = await client.get(f"/commerce/agent-runs/{run_id}/steps")
            assert steps_response.status_code == 200, steps_response.text
            steps = steps_response.json()
            assert steps_response.headers["cache-control"] == "no-store"
            assert len(steps["items"]) == 9
            assert [
                item["display"]["presentation"]["blocks"][0]["kind"]
                for item in steps["items"] if item["kind"] == "tool"
            ] == ["product_search", "product_detail", "order_detail", "order_status"]
            config = (await client.get("/demo/config")).json()
            assert config["environment"] == "demo" and config["deterministic"] is True
        assert not hasattr(app1.state, "ecommerce_agent_api_dependencies")
        async with factory() as session:
            run = await session.scalar(select(AgentRunRow).where(AgentRunRow.id == run_id))
            assert run is not None and run.status == RunStatus.SUCCEEDED.value
            turns = (await session.scalars(select(ConversationTurnRow).where(
                ConversationTurnRow.run_id == run_id,
            ))).all()
            assert {turn.role for turn in turns} == {"user", "assistant"}
        app2 = create_demo_app(settings=settings)
        async with app_lifespan(app2), httpx.AsyncClient(
            transport=httpx.ASGITransport(app2), base_url="http://demo",
        ) as client:
            assert (await client.get(f"/commerce/agent-runs/{run_id}/steps")).json() == steps
            history = await client.get(f"/agent/sessions/{session_id}")
            assert history.status_code == 200
            assert "259.00 CNY" in history.text
            assert history.json()["title"] == DEMO_PROMPTS[4][:40] + (
                "…" if len(DEMO_PROMPTS[4]) > 40 else ""
            )
            page = (await client.get(f"/agent/sessions/{session_id}/turns")).json()
            assert page["turns"][0]["presentation"] == result["presentation"]
            followup = await client.post("/agent/chat", json={
                "message": DEMO_PROMPTS[0], "client_request_id": str(uuid4()),
                "session_id": session_id,
            })
            assert followup.status_code == 200, followup.text
            assert followup.json()["session_id"] == session_id
            assert followup.json()["run_id"] != str(run_id)
            ambiguous = await client.post("/agent/chat", json={
                "message": "这个商品多少钱？", "client_request_id": str(uuid4()),
                "session_id": session_id,
            })
            assert ambiguous.status_code == 200, ambiguous.text
            assert ambiguous.json()["tool_calls"] == 0
            assert "请选择" in ambiguous.json()["answer"]
            wired = await client.post("/agent/chat", json={
                "message": f"查看商品 {DEMO_WIRED_PRODUCT} 的详情。",
                "client_request_id": str(uuid4()), "session_id": session_id,
            })
            assert wired.status_code == 200
            assert wired.json()["tool_calls"] == 1
            detail = wired.json()["presentation"]["blocks"][0]
            assert detail["kind"] == "product_detail"
            assert detail["data"]["product_id"] == str(DEMO_WIRED_PRODUCT)
            assert detail["data"]["price_minor"] == 9900
        assert not hasattr(app2.state, "ecommerce_agent_api_dependencies")
        # Fresh app and changed database price prove references do not retain prices.
        async with engine.begin() as connection:
            await connection.execute(update(ProductRow).where(
                ProductRow.tenant_id == DEMO_TENANT_A, ProductRow.id == DEMO_WIRED_PRODUCT,
            ).values(price_minor=12345))
        app3 = create_demo_app(settings=settings)
        async with app_lifespan(app3), httpx.AsyncClient(
            transport=httpx.ASGITransport(app3), base_url="http://demo",
        ) as client:
            for prompt in ("这个商品多少钱？", "查看这个商品的详情。"):
                current = await client.post("/agent/chat", json={
                    "message": prompt, "session_id": session_id,
                    "client_request_id": str(uuid4()),
                })
                assert current.status_code == 200, current.text
                assert current.json()["tool_calls"] == 1
                assert "123.45 CNY" in current.json()["answer"]
                assert current.json()["presentation"]["blocks"][0]["data"]["product_id"] == str(
                    DEMO_WIRED_PRODUCT
                )
            # Order references survived product-only turns. Durable claim loads the same state.
            for prompt in ("查询这个订单的物流。", "这个订单的详情呢？"):
                request_id = str(uuid4())
                admission = await client.post("/agent/requests", json={
                    "message": prompt, "session_id": session_id,
                    "client_request_id": request_id,
                })
                assert admission.status_code == 202, admission.text
                for _ in range(100):
                    completed = await client.get(f"/agent/requests/{request_id}/result")
                    if completed.status_code != 409:
                        break
                    await asyncio.sleep(0.05)
                assert completed.status_code == 200, completed.text
                assert completed.json()["tool_calls"] == 1
                assert completed.json()["presentation"]["blocks"][0]["data"]["order_no"] == (
                    "DEMO-10086"
                )
            # Stored identifiers carry no privilege: every lookup re-enters business tools.
            for refs, prompt in (
                (SessionReferences(product_ids=(DEMO_FOREIGN_PRODUCT,)), "这个商品多少钱？"),
                (SessionReferences(product_ids=(DEMO_INACTIVE_PRODUCT,)), "这个商品多少钱？"),
                (SessionReferences(order_numbers=(DEMO_OTHER_ORDER_NO,)), "这个订单的详情呢？"),
            ):
                async with engine.begin() as connection:
                    await connection.execute(update(AgentSessionRow).where(
                        AgentSessionRow.tenant_id == DEMO_TENANT_A,
                        AgentSessionRow.id == UUID(session_id),
                    ).values(references=refs.model_dump(mode="json")))
                denied = await client.post("/agent/chat", json={
                    "message": prompt, "session_id": session_id,
                    "client_request_id": str(uuid4()),
                })
                assert denied.status_code == 200, denied.text
                assert denied.json()["tool_calls"] == 1
                assert "无法查询该资源" in denied.json()["answer"]
                assert denied.json().get("presentation") is None

    finally:
        # This test owns only its synthetic fixture tenant in the test container.
        async with engine.begin() as connection:
            for table in reversed(Base.metadata.sorted_tables):
                if "tenant_id" in table.c:
                    await connection.execute(
                        delete(table).where(table.c.tenant_id == DEMO_TENANT_A)
                    )
                elif table.name == "tenants":
                    await connection.execute(delete(table).where(table.c.id == DEMO_TENANT_A))
        await engine.dispose()
