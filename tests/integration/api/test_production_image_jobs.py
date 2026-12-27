import asyncio
import base64
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.commerce.test_image_job_worker import output
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_production_image_queue_worker_and_scoped_http_snapshot(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ECOMMERCE_AGENT_IMAGE_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("ECOMMERCE_AGENT_OPENAI_IMAGES_MODEL", "image-test")
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.host == "api.openai.com"
        return httpx.Response(
            200,
            headers={"x-request-id": "image-job-http"},
            json={
                "data": [{"b64_json": base64.b64encode(output()).decode()}],
            },
        )

    monkeypatch.setattr(
        bootstrap,
        "_build_image_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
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
            reason="image job test",
        )
    finally:
        await engine.dispose()
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(
        tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject=owner.subject
    )
    body = {"client_request_id": str(uuid4()), "input": {"prompt": "PRIVATE_JOB_INPUT 商品主图"}}
    job_id = ""
    for restart in range(2):
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="https://test", headers=headers
            ) as client,
        ):
            submitted = await client.post("/commerce/image-jobs", json=body)
            assert submitted.status_code == (202 if restart == 0 else 200), submitted.text
            job = submitted.json()
            if restart:
                assert job["job_id"] == job_id and job["replayed"]
            job_id = job["job_id"]
            async with asyncio.timeout(8):
                while job["status"] not in {"succeeded", "failed", "interrupted"}:
                    await asyncio.sleep(0.05)
                    job = (await client.get(f"/commerce/image-jobs/{job_id}")).json()
            assert job["status"] == "succeeded", job
            assert job["usage"] is None and job["provider_request_id"] == "image-job-http"
            assert not {"blob_id", "tenant_id", "customer_id", "actor_subject", "trace_id"} & set(
                job
            )
            assert (
                await client.get(f"/commerce/assets/{job['output_asset_id']}/content")
            ).status_code == 200
            assert (await client.get("/commerce/image-jobs")).json()["items"][0]["job_id"] == job_id
            unauthenticated = await client.get(
                f"/commerce/image-jobs/{job_id}", headers={"Authorization": "Bearer invalid"}
            )
            assert (
                unauthenticated.status_code == 401
                and "PRIVATE_JOB_INPUT" not in unauthenticated.text
            )
            oversized = await client.post("/commerce/image-jobs", content=b"x" * 32769)
            assert oversized.status_code == 413
    assert calls == 1
