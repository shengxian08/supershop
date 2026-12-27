import asyncio
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.image_jobs import PostgresImageJobRepository
from ecommerce_agent.media.assets import AssetError, AssetScope
from ecommerce_agent.media.jobs import ImageJobInput
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
)

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def scope() -> AssetScope:
    assert MANAGER.subject is not None
    return AssetScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject)


async def test_job_receipt_is_idempotent_scoped_and_cancelled_before_claim(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresImageJobRepository(factory)
    request_id = uuid4()
    input = ImageJobInput(prompt="商品正面图")
    first = await repo.submit(scope(), request_id, uuid4(), input, "configured-image-model")
    assert first.status == "queued" and first.usage is None
    replay = await repo.submit(scope(), request_id, uuid4(), input, "changed-server-model")
    assert replay.job_id == first.job_id and replay.replayed
    assert replay.model == "configured-image-model"
    with pytest.raises(AssetError):
        await repo.submit(
            scope(), request_id, uuid4(), ImageJobInput(prompt="different"), first.model
        )
    assert FOREIGN.subject is not None
    with pytest.raises(AssetError):
        await repo.get(
            AssetScope(FOREIGN.tenant_id, FOREIGN.customer_id, FOREIGN.subject), first.job_id
        )
    cancelled = await repo.cancel(scope(), first.job_id)
    assert cancelled.status == "cancelled"
    assert await repo.claim(first.model) is None


async def test_one_running_job_per_tenant_and_no_double_claim(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresImageJobRepository(factory)
    for _ in range(4):
        await repo.submit(scope(), uuid4(), uuid4(), ImageJobInput(prompt="商品图"), "image-test")
    with pytest.raises(AssetError) as caught:
        await repo.submit(scope(), uuid4(), uuid4(), ImageJobInput(prompt="超出队列"), "image-test")
    assert caught.value.code == "ASSET_CAPACITY_EXCEEDED"
    claims = await asyncio.gather(*(repo.claim("image-test") for _ in range(4)))
    assert sum(claim is not None for claim in claims) == 1
    claim = next(claim for claim in claims if claim is not None)
    assert EDITOR.subject is not None
    other = AssetScope(EDITOR.tenant_id, EDITOR.customer_id, EDITOR.subject)
    with pytest.raises(AssetError):
        await repo.get(other, claim.job.job_id)
    with pytest.raises(AssetError):
        await repo.cancel(other, claim.job.job_id)
    assert await repo.list(other) == ()
    await repo.fail(claim, "interrupted")
    next_claim = await repo.claim("image-test")
    assert next_claim is not None and next_claim.job.job_id != claim.job.job_id
