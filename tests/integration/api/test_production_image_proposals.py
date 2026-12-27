import asyncio
import base64
from io import StringIO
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
    answer_response,
    app_lifespan,
    install_remote_stubs,
    production_logs,
)
from tests.integration.commerce.test_image_job_worker import output
from tests.integration.sessions.test_session_store import seed_owner

__all__ = ["production_logs"]

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_image_proposal_confirmation_enqueues_once_and_survives_restart(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    production_logs: StringIO,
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
    from ecommerce_agent.media.jobs import ImageJobInput
    from tests.unit.test_proposal_contracts import assert_strict_objects

    input = ImageJobInput(prompt="PRIVATE_IMAGE_PROPOSAL 商品主图")
    harness.responses.extend(
        [
            {
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "id": "fc_image",
                        "call_id": "call_image",
                        "name": "propose_image_task",
                        "status": "completed",
                        "arguments": input.model_dump_json(),
                    }
                ],
            },
            answer_response("图片方案已准备, 请核对确认。"),
        ]
    )
    path, digest = "", ""
    job_id = ""
    run_id = ""
    for restart in range(2):
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="https://test", headers=headers
            ) as client,
        ):
            if not restart:
                response = await client.post(
                    "/agent/chat",
                    json={"client_request_id": str(uuid4()), "message": "准备图片生成方案"},
                )
                assert response.status_code == 200, response.text
                run_id = response.json()["run_id"]
                tools = harness.model_inputs[0]["tools"]
                assert isinstance(tools, list)
                for tool in tools:
                    assert_strict_objects(tool["parameters"])
                    assert "confirm" not in tool["name"]
                assert calls == 0
                assert (await client.get("/commerce/image-jobs")).json()["items"] == []
                proposals = (await client.get("/commerce/image-proposals")).json()["items"]
                assert len(proposals) == 1 and proposals[0]["status"] == "pending"
                path = "/commerce/image-proposals/" + proposals[0]["proposal_id"]
                digest = proposals[0]["digest"]
                assert (
                    await client.post(path + "/confirm", json={"digest": "0" * 64})
                ).status_code == 409
                assert (
                    await client.post(
                        path + "/confirm", json={"digest": digest, "model": "injected"}
                    )
                ).status_code == 422
            steps = await client.get(f"/commerce/agent-runs/{run_id}/steps")
            assert steps.status_code == 200, steps.text
            assert steps.headers["cache-control"] == "no-store"
            assert [s["kind"] for s in steps.json()["items"]] == ["model", "tool", "model"]
            assert all(s["status"] == "succeeded" for s in steps.json()["items"])
            assert (
                steps.json()["items"][1]["display"]["proposal"]["proposal_id"]
                == path.rsplit("/", 1)[1]
            )
            assert "PRIVATE_IMAGE_PROPOSAL" in steps.text
            assert digest not in steps.text and "call_image" not in steps.text
            links = await client.get(f"/commerce/agent-runs/{run_id}/proposals")
            assert links.status_code == 200, links.text
            assert links.json()["items"][0]["kind"] == "image"
            assert links.json()["items"][0]["proposal_id"] == path.rsplit("/", 1)[1]
            assert links.json()["items"][0]["status"] == ("accepted" if restart else "pending")
            assert "PRIVATE_IMAGE_PROPOSAL" not in links.text and digest not in links.text
            confirmed = await client.post(path + "/confirm", json={"digest": digest})
            assert confirmed.status_code == 200, confirmed.text
            proposal = confirmed.json()
            assert proposal["status"] == "accepted"
            if restart:
                assert proposal["job_id"] == job_id
            job_id = proposal["job_id"]
            job = (await client.get(f"/commerce/image-jobs/{job_id}")).json()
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
                and "PRIVATE_IMAGE_PROPOSAL" not in unauthenticated.text
            )
            oversized = await client.post("/commerce/image-proposals", content=b"x" * 32769)
            assert oversized.status_code == 413
    assert calls == 1
    assert len(harness.model_inputs) == 2
    assert "PRIVATE_IMAGE_PROPOSAL" not in production_logs.getvalue()
    assert digest not in production_logs.getvalue()
    assert response.json()["status"] == "success"
    assert "本次运行创建了提案" in response.json()["answer"]
