from io import StringIO
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.modules.catalog.test_catalog_management import EDITOR, FOREIGN, MANAGER
from tests.integration.sessions.test_execution_steps import event, factory, owner, started
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "production_logs"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_steps_auth_current_role_cursor_cache_and_log_privacy(
    factory: async_sessionmaker[AsyncSession],
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
) -> None:
    run, repo = await started(factory), PostgresStepStore(factory)
    for e in (event(), event(done=True), event(tool=True), event(tool=True, done=True)):
        await repo.record(owner(), run, e)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    settings = production_settings(
        database_url=SecretStr(migrated_postgres_url),
        auth_issuer="https://phase2a-issuer.example.test",
        auth_audience="phase2a-ecommerce",
        auth_jwks_url="https://phase2a-issuer.example.test/jwks",
    )
    app = bootstrap.create_production_app(settings=settings)
    path = f"/commerce/agent-runs/{run}/steps"
    async with (
        app_lifespan(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test") as client,
    ):
        assert (await client.get(path)).status_code == 401
        for actor, status in ((MANAGER, 200), (EDITOR, 404), (FOREIGN, 404)):
            headers = harness.headers(
                tenant_id=actor.tenant_id, customer_id=actor.customer_id, subject=actor.subject
            )
            response = await client.get(path, headers=headers)
            assert response.status_code == status, response.text
            assert response.headers["cache-control"] == "no-store"
        headers = harness.headers(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject=MANAGER.subject
        )
        for cursor in ("-1", "2001", "PRIVATE_CURSOR"):
            response = await client.get(path + "?after=" + cursor, headers=headers)
            assert response.status_code == 422 and "PRIVATE_CURSOR" not in response.text
            assert response.headers["cache-control"] == "no-store"
        assert (
            await client.get(f"/commerce/agent-runs/{uuid4()}/steps", headers=headers)
        ).status_code == 404
        response = await client.get(path + "?after=1", headers=headers)
        assert [item["sequence"] for item in response.json()["items"]] == [2]
        async with factory.begin() as session:
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
        response = await client.get(path, headers=headers)
        assert response.status_code == 200 and response.json()["access_role"] is None
        assert [item["sequence"] for item in response.json()["items"]] == [1]
        assert "PRIVATE_IMAGE" not in response.text
    assert "PRIVATE_IMAGE" not in production_logs.getvalue()
