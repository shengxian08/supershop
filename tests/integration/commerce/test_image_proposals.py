import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.image_proposals import ImageProposalService
from ecommerce_agent.infrastructure.database.image_jobs import PostgresImageJobRepository
from ecommerce_agent.infrastructure.database.image_proposals import PostgresImageProposalRepository
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    ImageAssetRow,
    ImageJobRow,
    ImageProposalRow,
)
from ecommerce_agent.media.assets import AssetError, AssetScope
from ecommerce_agent.media.contracts import RasterImage
from ecommerce_agent.media.jobs import ImageJobInput
from ecommerce_agent.tools.adapters.propose_image_task import ProposeImageTaskTool
from ecommerce_agent.tools.contracts import ToolContext, to_json_object
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from tests.infrastructure.models.test_asset_raster import raster
from tests.integration.commerce.test_image_assets import service
from tests.integration.commerce.test_image_jobs import scope
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
)

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_image_proposal_is_not_a_job_and_confirmation_is_atomic_idempotent(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = PostgresImageProposalRepository(factory)
    request = uuid4()
    input = ImageJobInput(prompt="白色背景的商品图")
    proposal = await repo.propose(scope(), request, uuid4(), input, "images-test")
    assert proposal.status == "pending" and proposal.job_id is None
    assert (await repo.propose(scope(), request, uuid4(), input, "new-model")) == proposal
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ImageJobRow)) == 0
        assert await session.scalar(select(func.count()).select_from(ImageAssetRow)) == 0
    with pytest.raises(AssetError):
        await repo.confirm(scope(), proposal.proposal_id, "0" * 64, "images-test")
    results = await asyncio.gather(
        *(
            repo.confirm(scope(), proposal.proposal_id, proposal.digest, "images-test")
            for _ in range(4)
        )
    )
    assert all(result == results[0] for result in results)
    assert results[0].status == "accepted" and results[0].job_id is not None
    assert (await repo.reject(scope(), proposal.proposal_id)) == results[0]
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ImageJobRow)) == 1
        assert await session.scalar(select(func.count()).select_from(ImageAssetRow)) == 1


@pytest.mark.parametrize(
    "reason", ["expired", "rejected", "model", "revoked", "foreign", "owner", "rollback"]
)
async def test_image_confirmation_denials_never_enqueue(
    factory: async_sessionmaker[AsyncSession],
    reason: str,
) -> None:
    repo = PostgresImageProposalRepository(factory)
    proposal = await repo.propose(
        scope(), uuid4(), uuid4(), ImageJobInput(prompt="商品图"), "images-test"
    )
    who = scope()
    if reason in {"foreign", "owner"}:
        actor = FOREIGN if reason == "foreign" else EDITOR
        assert actor.subject is not None
        who = AssetScope(actor.tenant_id, actor.customer_id, actor.subject)
        assert await repo.list(who) == ()
    if reason == "rejected":
        await repo.reject(who, proposal.proposal_id)
    async with factory.begin() as session:
        if reason == "expired":
            await session.execute(
                update(ImageProposalRow).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        if reason == "revoked":
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
        if reason == "rollback":
            await session.execute(
                text(
                    "ALTER TABLE image_proposals ADD CONSTRAINT fail_accept "
                    "CHECK (status <> 'accepted') NOT VALID"
                )
            )
    try:
        if reason in {"revoked", "foreign", "owner", "rollback"}:
            with pytest.raises(AssetError):
                await repo.confirm(who, proposal.proposal_id, proposal.digest, "images-test")
        else:
            result = await repo.confirm(
                who,
                proposal.proposal_id,
                proposal.digest,
                "changed" if reason == "model" else "images-test",
            )
            assert (
                result.status
                == {"model": "stale", "expired": "expired", "rejected": "rejected"}[reason]
            )
    finally:
        if reason == "rollback":
            async with factory.begin() as session:
                await session.execute(
                    text("ALTER TABLE image_proposals DROP CONSTRAINT fail_accept")
                )
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ImageJobRow)) == 0
        assert await session.scalar(select(func.count()).select_from(ImageAssetRow)) == 0
    if reason == "rollback":
        assert (await repo.get(scope(), proposal.proposal_id)).status == "pending"


@pytest.mark.parametrize("change", ["none", "hash", "failed"])
async def test_edit_reference_snapshot_is_bound_and_revalidated(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    change: str,
) -> None:
    uploaded = await service(factory, tmp_path).upload(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        image=RasterImage(data=raster(), media_type="image/png"),
    )
    repo = PostgresImageProposalRepository(factory)
    input = ImageJobInput(
        prompt="保留商品外观", operation="edit", input_asset_ids=(uploaded.asset.asset_id,)
    )
    proposal = await repo.propose(scope(), uuid4(), uuid4(), input, "image-test")
    assert proposal.references[0].sha256 == uploaded.asset.sha256
    assert (
        await PostgresImageProposalRepository(factory).get(scope(), proposal.proposal_id)
    ) == proposal
    if change != "none":
        async with factory.begin() as session:
            row = await session.get(ImageAssetRow, (scope().tenant_id, uploaded.asset.asset_id))
            assert row is not None
            if change == "hash":
                row.sha256 = "0" * 64
            else:
                row.status = "failed"
                row.ready_at = None
    result = await repo.confirm(scope(), proposal.proposal_id, proposal.digest, "image-test")
    assert result.status == ("accepted" if change == "none" else "stale")
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ImageJobRow)) == (
            1 if change == "none" else 0
        )


async def test_capacity_failure_keeps_approval_pending_for_same_digest_retry(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, jobs = PostgresImageProposalRepository(factory), PostgresImageJobRepository(factory)
    input = ImageJobInput(prompt="容量恢复后生成")
    proposal = await repo.propose(scope(), uuid4(), uuid4(), input, "image-test")
    queued = [await jobs.submit(scope(), uuid4(), uuid4(), input, "image-test") for _ in range(4)]
    with pytest.raises(AssetError) as error:
        await repo.confirm(scope(), proposal.proposal_id, proposal.digest, "image-test")
    assert error.value.code == "ASSET_CAPACITY_EXCEEDED"
    assert (await repo.get(scope(), proposal.proposal_id)).status == "pending"
    await jobs.cancel(scope(), queued[0].job_id)
    assert (
        await repo.confirm(scope(), proposal.proposal_id, proposal.digest, "image-test")
    ).status == "accepted"


@pytest.mark.parametrize("expire_while_waiting", [False, True])
async def test_confirmation_takes_admission_lock_before_reference_row_locks(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    expire_while_waiting: bool,
) -> None:
    uploaded = await service(factory, tmp_path).upload(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        image=RasterImage(data=raster(), media_type="image/png"),
    )
    repo = PostgresImageProposalRepository(factory)
    proposal = await repo.propose(
        scope(),
        uuid4(),
        uuid4(),
        ImageJobInput(
            prompt="编辑商品图",
            operation="edit",
            input_asset_ids=(uploaded.asset.asset_id,),
        ),
        "image-test",
    )
    if expire_while_waiting:
        async with factory.begin() as session:
            await session.execute(
                update(ImageProposalRow).values(expires_at=datetime.now(UTC) + timedelta(seconds=1))
            )
    confirmation = None
    try:
        async with factory.begin() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"image-assets:{scope().tenant_id}"},
            )
            confirmation = asyncio.create_task(
                repo.confirm(scope(), proposal.proposal_id, proposal.digest, "image-test")
            )
            async with asyncio.timeout(3):
                while not await session.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks "
                        "WHERE locktype = 'advisory' AND NOT granted)"
                    )
                ):
                    await asyncio.sleep(0.01)
            # Mirrors reserve's next lock. It must remain available while approval waits
            # for admission, otherwise the two paths can form a lock cycle.
            await session.execute(text("SET LOCAL lock_timeout = '200ms'"))
            assert await session.get(
                ImageAssetRow, (scope().tenant_id, uploaded.asset.asset_id), with_for_update=True
            )
            if expire_while_waiting:
                await asyncio.sleep(1.05)
        assert (await confirmation).status == ("expired" if expire_while_waiting else "accepted")
    finally:
        if confirmation is not None:
            if not confirmation.done():
                confirmation.cancel()
            await asyncio.gather(confirmation, return_exceptions=True)


async def test_image_tool_rejects_authority_injection_and_replays_within_run(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    tool = ProposeImageTaskTool(
        ImageProposalService(PostgresImageProposalRepository(factory), model="image-test")
    )
    context = ToolContext(MANAGER, trace_id=uuid4(), run_id=uuid4())
    arguments = ImageJobInput(prompt="商品图").model_dump(mode="json")
    first = await tool.invoke(context=context, arguments=to_json_object(arguments))
    assert first.status == "pending" and first.requires_explicit_confirmation
    assert await tool.invoke(context=context, arguments=to_json_object(arguments)) == first
    for extra in (
        {"confirmed": True},
        {"model": "another"},
        {"actor_subject": "admin"},
        {"operation": "execute"},
    ):
        with pytest.raises(ToolArgumentValidationError):
            await tool.invoke(context=context, arguments=to_json_object({**arguments, **extra}))
    with pytest.raises(ToolRejectedError):
        await tool.invoke(context=ToolContext(MANAGER), arguments=to_json_object(arguments))
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ImageProposalRow)) == 1
        assert await session.scalar(select(func.count()).select_from(ImageJobRow)) == 0
