from io import StringIO

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_reconciliation_reviews import prepared
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
)
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "production_logs"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_production_overview_auth_scope_cache_and_privacy(
    factory: async_sessionmaker[AsyncSession],
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
) -> None:
    report = await prepared(factory)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    settings = production_settings(
        database_url=SecretStr(migrated_postgres_url),
        auth_issuer="https://phase2a-issuer.example.test",
        auth_audience="phase2a-ecommerce",
        auth_jwks_url="https://phase2a-issuer.example.test/jwks",
    )
    app = bootstrap.create_production_app(settings=settings)
    path = "/commerce/merchant/overview"
    async with (
        app_lifespan(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test") as client,
    ):
        assert (await client.get(path)).status_code == 401
        for actor, expected in [(MANAGER, 200), (EDITOR, 403), (FOREIGN, 200)]:
            headers = harness.headers(
                tenant_id=actor.tenant_id, customer_id=actor.customer_id, subject=actor.subject
            )
            result = await client.get(path, headers=headers)
            assert result.status_code == expected, result.text
            assert result.headers["cache-control"] == "no-store"
            if expected == 200:
                body = result.json()
                assert set(body) == {"version", "snapshot_at", "buckets"}
                assert body["buckets"][4]["count"] == (2 if actor == MANAGER else 0)
                assert all(set(b) == {"kind", "count", "capped"} for b in body["buckets"])
                assert str(report) not in result.text and "private" not in result.text
        async with factory.begin() as session:
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
        headers = harness.headers(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject=MANAGER.subject
        )
        assert (await client.get(path, headers=headers)).status_code == 403
    assert str(report) not in production_logs.getvalue()
