from uuid import uuid4

import httpx
import pytest

from tests.commerce.test_address_book import shipping
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_address_book_http_restart_private_validation_and_identity(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(
        tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject=owner.subject
    )
    request_id = str(uuid4())
    body = {
        "client_request_id": request_id,
        "expected_version": 0,
        "operation": "create",
        "shipping": shipping().model_dump(),
        "label": "家",
    }
    for attempt in range(2):
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://test", headers=headers
            ) as client,
        ):
            book = await client.get("/commerce/addresses")
            assert book.status_code == 200 and book.headers["cache-control"] == "no-store"
            assert len(book.json()["items"]) == attempt
            saved = await client.post("/commerce/addresses/changes", json=body)
            assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
            assert "PRIVATE" not in saved.text
            receipt = await client.get("/commerce/addresses/receipts/" + request_id)
            assert receipt.json() == saved.json()
            foreign = harness.headers(
                tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject="other-subject"
            )
            assert (await client.get("/commerce/addresses", headers=foreign)).json()["items"] == []
            assert (
                await client.get("/commerce/addresses/receipts/" + request_id, headers=foreign)
            ).status_code == 404
            invalid = {**body, "operation": "delete"}
            rejected = await client.post("/commerce/addresses/changes", json=invalid)
            assert rejected.status_code == 422 and "PRIVATE" not in rejected.text
            huge = await client.post("/commerce/addresses/changes", content=b"x" * 32769)
            assert huge.status_code == 413
    assert "PRIVATE_RECIPIENT" not in caplog.text and "PRIVATE_STREET" not in caplog.text
