from io import StringIO
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.infrastructure.database.catalog_proposals import (
    PostgresCatalogProposalRepository,
)
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_proposals import create_input
from tests.integration.commerce.test_proposals import scope as catalog_scope
from tests.integration.commerce.test_run_proposal_links import owned_run
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
)
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "production_logs"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_production_run_links_auth_scope_cache_and_privacy(
    factory: async_sessionmaker[AsyncSession],
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
) -> None:
    run = await owned_run(factory)
    proposal = await PostgresCatalogProposalRepository(factory).propose(
        catalog_scope(), uuid4(), uuid4(), create_input(), source_run_id=run
    )
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    settings = production_settings(
        database_url=SecretStr(migrated_postgres_url),
        auth_issuer="https://phase2a-issuer.example.test",
        auth_audience="phase2a-ecommerce",
        auth_jwks_url="https://phase2a-issuer.example.test/jwks",
    )
    app = bootstrap.create_production_app(settings=settings)
    path = f"/commerce/agent-runs/{run}/proposals"
    async with (
        app_lifespan(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test") as client,
    ):
        assert (await client.get(path)).status_code == 401
        for actor, expected in [(MANAGER, 200), (EDITOR, 404), (FOREIGN, 404)]:
            headers = harness.headers(
                tenant_id=actor.tenant_id, customer_id=actor.customer_id, subject=actor.subject
            )
            result = await client.get(path, headers=headers)
            assert result.status_code == expected, result.text
            assert result.headers["cache-control"] == "no-store"
            if expected == 200:
                body = result.json()
                assert set(body) == {
                    "version", "run_id", "access_role", "items", "has_more", "next_cursor",
                }
                assert body["items"][0]["proposal_id"] == str(proposal.proposal_id)
                assert body["items"][0]["kind"] == "catalog"
                assert "input" not in result.text and proposal.digest not in result.text
                malformed = await client.get(
                    path + "?cursor=catalog:PRIVATE_CURSOR", headers=headers
                )
                assert malformed.status_code == 422 and "PRIVATE_CURSOR" not in malformed.text
                assert malformed.headers["cache-control"] == "no-store"
                assert (
                    await client.get(path + f"?cursor=catalog:{uuid4()}", headers=headers)
                ).status_code == 404
        async with factory.begin() as session:
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
        headers = harness.headers(
            tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject=MANAGER.subject
        )
        customer_page = await client.get(path, headers=headers)
        assert customer_page.status_code == 200
        assert customer_page.json()["access_role"] is None
        assert customer_page.json()["items"] == []
        hidden_cursor = await client.get(
            path + f"?cursor=catalog:{proposal.proposal_id}", headers=headers
        )
        assert hidden_cursor.status_code == 404
    assert proposal.digest not in production_logs.getvalue()
