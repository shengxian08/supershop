import asyncio
import base64
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from PIL import Image, PngImagePlugin
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.image_jobs import ImageJobService
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.image_jobs import PostgresImageJobRepository
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    ImageAssetAuditRow,
    ImageAssetRow,
    ImageJobRow,
)
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.infrastructure.media.generated import GeneratedImageVerifier
from ecommerce_agent.infrastructure.models.openai_images import (
    OpenAIImagesOptions,
    OpenAIImagesProvider,
)
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import ImageResult
from ecommerce_agent.media.jobs import ImageJobInput
from tests.integration.commerce.test_image_jobs import scope
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("cancel", [False, True])
async def test_post_response_failure_preserves_known_billing_metadata(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path, cancel: bool
) -> None:
    repo = PostgresImageJobRepository(factory)
    job = await repo.submit(scope(), uuid4(), uuid4(), ImageJobInput(prompt="商品"), "image-test")

    class RejectingVerifier:
        async def verify(self, result: ImageResult, request: ImageJobInput) -> None:
            if cancel:
                await repo.cancel(scope(), job.job_id)
            else:
                raise ValueError("private validation detail")

    payload: dict[str, object] = {"data": [{"b64_json": base64.b64encode(output()).decode()}]}
    if not cancel:
        payload["usage"] = {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"x-request-id": "known-request"}, json=payload)
        )
    ) as client:
        provider = OpenAIImagesProvider(
            client=client,
            options=OpenAIImagesOptions(api_key=SecretStr("test"), model="image-test"),
        )
        service = ImageJobService(
            repo, FileBlobStore(tmp_path), provider, RejectingVerifier(), model="image-test"
        )
        assert await service.process_one()
    done = await repo.get(scope(), job.job_id)
    assert done.status == ("cancelled" if cancel else "failed")
    assert done.provider_request_id == "known-request"
    assert done.output_asset_id is None
    assert (
        (done.usage is None)
        if cancel
        else (done.usage is not None and done.usage.total_tokens == 3)
    )
    assert not await service.process_one()


@pytest.mark.parametrize("revoke", [False, True])
async def test_finish_rechecks_permission_and_commits_asset_job_audit_atomically(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path, revoke: bool
) -> None:
    repo = PostgresImageJobRepository(factory)

    class ChangeBeforeCommit:
        async def verify(self, result: ImageResult, request: ImageJobInput) -> None:
            async with factory.begin() as session:
                if revoke:
                    await session.execute(
                        update(CatalogMembershipRow)
                        .where(
                            CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                            CatalogMembershipRow.actor_subject == MANAGER.subject,
                        )
                        .values(is_active=False)
                    )
                else:
                    await session.execute(
                        text(
                            "ALTER TABLE image_asset_audit ADD CONSTRAINT "
                            "test_reject_job_audit CHECK (false) NOT VALID"
                        )
                    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                headers={"x-request-id": "known-request"},
                json={
                    "data": [{"b64_json": base64.b64encode(output()).decode()}],
                    "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
                },
            )
        )
    ) as client:
        provider = OpenAIImagesProvider(
            client=client,
            options=OpenAIImagesOptions(api_key=SecretStr("test"), model="image-test"),
        )
        app = ImageJobService(
            repo, FileBlobStore(tmp_path), provider, ChangeBeforeCommit(), model="image-test"
        )
        job = await repo.submit(
            scope(), uuid4(), uuid4(), ImageJobInput(prompt="商品图"), "image-test"
        )
        try:
            assert await app.process_one()
            async with factory() as session:
                row = await session.get(ImageJobRow, (MANAGER.tenant_id, job.job_id))
                assert row is not None and row.status == "failed"
                assert row.error_code == ("permission_revoked" if revoke else "storage_unavailable")
                assert row.provider_request_id == "known-request" and row.usage is not None
                asset = await session.get(ImageAssetRow, (MANAGER.tenant_id, row.asset_id))
                assert asset is not None and asset.status == "failed"
                assert (
                    await session.scalar(select(func.count()).select_from(ImageAssetAuditRow)) == 0
                )
        finally:
            async with factory.begin() as session:
                await session.execute(
                    text(
                        "ALTER TABLE image_asset_audit DROP CONSTRAINT IF EXISTS "
                        "test_reject_job_audit"
                    )
                )


def output() -> bytes:
    buffer = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("provenance-test", "PRESERVE_PROVIDER_METADATA")
    Image.new("RGB", (1024, 1024), "teal").save(buffer, format="PNG", pnginfo=metadata)
    return buffer.getvalue()


async def test_real_adapter_generate_edit_and_asset_commit_without_stripping_provenance(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    data = output()
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"x-request-id": "image-request-test"},
            json={
                "data": [{"b64_json": base64.b64encode(data).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
            },
        )

    repo, blobs = PostgresImageJobRepository(factory), FileBlobStore(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIImagesProvider(
            client=client,
            options=OpenAIImagesOptions(api_key=SecretStr("test-key"), model="image-test"),
        )
        app = ImageJobService(repo, blobs, provider, GeneratedImageVerifier(), model="image-test")
        job = await app.submit(
            actor=MANAGER,
            client_request_id=uuid4(),
            trace_id=uuid4(),
            input=ImageJobInput(prompt="商品图"),
        )
        assert await app.process_one()
        done = await app.get(actor=MANAGER, job_id=job.job_id)
        assert (
            done.status == "succeeded" and done.usage is not None and done.usage.total_tokens == 30
        )
        assert done.output_asset_id is not None
        ticket = await PostgresImageAssetRepository(factory).get(scope(), done.output_asset_id)
        assert ticket.asset.source == "generated"
        assert await blobs.get(ticket.blob, ticket.asset.byte_size, ticket.asset.sha256) == data
        edit = await app.submit(
            actor=MANAGER,
            client_request_id=uuid4(),
            trace_id=uuid4(),
            input=ImageJobInput(
                prompt="修改背景", operation="edit", input_asset_ids=(done.output_asset_id,)
            ),
        )
        assert await app.process_one()
        result = await app.get(actor=MANAGER, job_id=edit.job_id)
        assert result.status == "succeeded"
        assert len(calls) == 2 and calls[1].url.path == "/v1/images/edits"
        assert json.loads(calls[1].content)["images"][0]["image_url"].startswith(
            "data:image/png;base64,"
        )
        assert not await app.process_one()


async def test_cancel_running_call_and_expired_claim_never_automatically_retry(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    started = asyncio.Event()
    calls = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("Cancelled call cannot return")

    repo = PostgresImageJobRepository(factory)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIImagesProvider(
            client=client,
            options=OpenAIImagesOptions(api_key=SecretStr("test-key"), model="image-test"),
        )
        app = ImageJobService(
            repo, FileBlobStore(tmp_path), provider, GeneratedImageVerifier(), model="image-test"
        )
        job = await app.submit(
            actor=MANAGER,
            client_request_id=uuid4(),
            trace_id=uuid4(),
            input=ImageJobInput(prompt="商品图"),
        )
        task = asyncio.create_task(app.process_one())
        await asyncio.wait_for(started.wait(), 5)
        await app.cancel(actor=MANAGER, job_id=job.job_id)
        assert await asyncio.wait_for(task, 5)
        assert (await app.get(actor=MANAGER, job_id=job.job_id)).status == "cancelled"
        assert calls == 1 and not await app.process_one()
        other = await app.submit(
            actor=MANAGER,
            client_request_id=uuid4(),
            trace_id=uuid4(),
            input=ImageJobInput(prompt="另一张"),
        )
        assert await repo.claim("image-test")
        async with factory.begin() as session:
            await session.execute(
                update(ImageJobRow)
                .where(ImageJobRow.id == other.job_id)
                .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert await repo.expire() == 1
        assert (await repo.get(scope(), other.job_id)).status == "interrupted"
        assert not await app.process_one() and calls == 1
        async with factory() as session:
            row = await session.scalar(select(ImageJobRow).where(ImageJobRow.id == other.job_id))
            assert row is not None
            with pytest.raises(AssetError):
                await PostgresImageAssetRepository(factory).get(scope(), row.asset_id)
