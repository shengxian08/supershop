from io import StringIO
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_reconciliation_reviews import prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "production_logs"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("lost_response", [False, True])
async def test_human_review_production_identity_and_restart_replay(
    factory: async_sessionmaker[AsyncSession],
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
    lost_response: bool,
) -> None:
    report_id = await prepared(factory)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    settings = production_settings(
        database_url=SecretStr(migrated_postgres_url),
        auth_issuer="https://phase2a-issuer.example.test",
        auth_audience="phase2a-ecommerce",
        auth_jwks_url="https://phase2a-issuer.example.test/jwks",
    )
    headers = harness.headers(
        tenant_id=MANAGER.tenant_id, customer_id=MANAGER.customer_id, subject=MANAGER.subject
    )
    base = "/commerce/merchant/reconciliation-reviews"
    path = f"{base}/{report_id}/entries/1"
    request_id = str(uuid4())
    note = "PRIVATE_HUMAN_REVIEW_NOTE"
    body = {
        "client_request_id": request_id,
        "expected_version": 0,
        "action": "begin",
        "note": note,
    }
    app = bootstrap.create_production_app(settings=settings)

    class ResponseLoss(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self.inner = httpx.ASGITransport(app)
            self.drop = lost_response

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            response = await self.inner.handle_async_request(request)
            if self.drop and request.method == "POST" and response.status_code == 200:
                self.drop = False
                await response.aclose()
                raise httpx.ReadError("synthetic response loss after app commit", request=request)
            return response

        async def aclose(self) -> None:
            await self.inner.aclose()

    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=ResponseLoss(),
            base_url="https://test",
        ) as client,
    ):
        queue = await client.get(base + "/queue", headers=headers)
        assert queue.status_code == 200, queue.text
        assert queue.headers["cache-control"] == "no-store"
        initial = await client.get(path, headers=headers)
        assert initial.status_code == 200 and initial.json()["item"]["review"]["version"] == 0
        if lost_response:
            with pytest.raises(httpx.ReadError):
                await client.post(path, headers=headers, json=body)
            admitted = await client.get(base + "/requests/" + request_id, headers=headers)
            assert admitted.json()["replayed"]
        else:
            admitted = await client.post(path, headers=headers, json=body)
        assert admitted.status_code == 200, admitted.text
        assert admitted.json()["event"]["version"] == 1
        assert (await client.post(path, headers=headers, json=body)).json()["replayed"]
        assert (
            await client.post(path, headers=headers, json=body | {"amount_minor": 1})
        ).status_code == 422
        assert (await client.post(path, headers=headers, content=b"x" * 32769)).status_code == 413
        assert (await client.get(path)).status_code == 401
    restarted = bootstrap.create_production_app(settings=settings)
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="https://test",
        ) as client,
    ):
        recovery = await client.get(base + "/requests/" + request_id, headers=headers)
        assert recovery.status_code == 200, recovery.text
        assert recovery.json()["event"] == admitted.json()["event"]
        assert len(recovery.json()["current"]["events"]) == 1
        assert note not in (await client.get(base + "/queue", headers=headers)).text
        other = harness.headers(
            tenant_id=MANAGER.tenant_id,
            customer_id=MANAGER.customer_id,
            subject="different-subject",
        )
        assert (
            await client.get(base + "/requests/" + request_id, headers=other)
        ).status_code == 403
        after = await client.post(
            path,
            headers=headers,
            json={
                "client_request_id": str(uuid4()),
                "expected_version": 1,
                "action": "record",
                "note": "PRIVATE_RECORDED_CONCLUSION",
            },
        )
        assert (
            after.status_code == 200 and after.json()["current"]["item"]["review"]["version"] == 2
        )
        old = (await client.get(base + "/requests/" + request_id, headers=headers)).json()
        assert old["event"]["version"] == 1 and old["current"]["item"]["review"]["version"] == 2
    assert note not in production_logs.getvalue()
    assert "PRIVATE_RECORDED_CONCLUSION" not in production_logs.getvalue()
