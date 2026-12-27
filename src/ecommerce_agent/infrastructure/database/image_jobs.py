"""Database-owned admission and one-shot claims for paid image operations."""

import hashlib
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from ecommerce_agent.infrastructure.database.image_assets import (
    PostgresImageAssetRepository,
    _safe,
    _ticket,
)
from ecommerce_agent.infrastructure.database.models import (
    ImageAssetAuditRow,
    ImageAssetRow,
    ImageBlobAttemptRow,
    ImageJobRow,
)
from ecommerce_agent.media.assets import AssetError, AssetScope, AssetTicket, BlobKey
from ecommerce_agent.media.contracts import ImageResult, ImageUsage
from ecommerce_agent.media.errors import ImageErrorCategory, valid_provider_request_id
from ecommerce_agent.media.jobs import ImageJobClaim, ImageJobInput, ImageJobView, JobStatus

_OUTPUT_BYTES = 16_777_216
_TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
_FAILURES = {category.value for category in ImageErrorCategory} | {
    "permission_revoked",
    "configuration_changed",
    "queue_expired",
    "interrupted",
    "storage_unavailable",
    "cancelled",
}


def _scope(row: ImageJobRow) -> AssetScope:
    return AssetScope(row.tenant_id, row.customer_id, row.actor_subject)


def _view(row: ImageJobRow, *, replayed: bool = False) -> ImageJobView:
    return ImageJobView(
        row.id,
        row.client_request_id,
        cast(JobStatus, row.status),
        row.model,
        ImageJobInput.model_validate(row.input_snapshot),
        row.created_at,
        row.started_at,
        row.finished_at,
        row.asset_id if row.status == "succeeded" else None,
        row.error_code,
        ImageUsage.model_validate(row.usage) if row.usage is not None else None,
        row.provider_request_id,
        replayed,
    )


class PostgresImageJobRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._assets = PostgresImageAssetRepository(factory)

    async def _clock(self, session: AsyncSession) -> datetime:
        return cast(datetime, await session.scalar(select(func.clock_timestamp())))

    async def _inputs(
        self, session: AsyncSession, scope: AssetScope, input: ImageJobInput
    ) -> tuple[AssetTicket, ...]:
        if not input.input_asset_ids:
            return ()
        rows = (
            await session.scalars(
                select(ImageAssetRow)
                .where(
                    ImageAssetRow.tenant_id == scope.tenant_id,
                    ImageAssetRow.id.in_(input.input_asset_ids),
                    ImageAssetRow.status == "ready",
                )
                .order_by(ImageAssetRow.id)
                .with_for_update(read=True)
            )
        ).all()
        if (
            len(rows) != len(input.input_asset_ids)
            or sum(row.byte_size for row in rows) > 20_971_520
            or any(row.byte_size > 10_485_760 for row in rows)
        ):
            raise AssetError("INVALID_IMAGE")
        indexed = {row.id: _ticket(row) for row in rows}
        return tuple(indexed[key] for key in input.input_asset_ids)

    async def _output_capacity(self, session: AsyncSession, tenant_id: UUID) -> None:
        count = await session.scalar(
            select(func.count())
            .select_from(ImageAssetRow)
            .where(ImageAssetRow.tenant_id == tenant_id)
        )
        attempts = await session.scalar(
            select(func.count())
            .select_from(ImageBlobAttemptRow)
            .where(ImageBlobAttemptRow.tenant_id == tenant_id)
        )
        size = await session.scalar(
            select(func.coalesce(func.sum(ImageBlobAttemptRow.byte_size), 0)).where(
                ImageBlobAttemptRow.tenant_id == tenant_id, ImageBlobAttemptRow.deleted_at.is_(None)
            )
        )
        if (
            (count or 0) >= 10000
            or (attempts or 0) >= 20000
            or (size or 0) + _OUTPUT_BYTES > 1_073_741_824
        ):
            raise AssetError("ASSET_CAPACITY_EXCEEDED")

    @_safe
    async def submit(
        self, scope: AssetScope, request_id: UUID, trace_id: UUID, input: ImageJobInput, model: str
    ) -> ImageJobView:
        async with self._assets._transaction() as session:
            return await self.submit_in_transaction(
                session, scope, request_id, trace_id, input, model
            )

    async def submit_in_transaction(
        self,
        session: AsyncSession,
        scope: AssetScope,
        request_id: UUID,
        trace_id: UUID,
        input: ImageJobInput,
        model: str,
    ) -> ImageJobView:
        if (
            not isinstance(request_id, UUID)
            or not isinstance(trace_id, UUID)
            or not isinstance(model, str)
            or not 1 <= len(model) <= 256
            or any(not 0x21 <= ord(char) <= 0x7E for char in model)
        ):
            raise AssetError("INVALID_IMAGE")
        try:
            input = ImageJobInput.model_validate(input.model_dump())
        except (ValidationError, AttributeError):
            raise AssetError("INVALID_IMAGE") from None
        fingerprint = hashlib.sha256(input.model_dump_json().encode()).hexdigest()
        await self._assets._authorize(session, scope)
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": "image-assets:" + str(scope.tenant_id)},
        )
        previous = await session.scalar(
            select(ImageJobRow).where(
                ImageJobRow.tenant_id == scope.tenant_id,
                ImageJobRow.customer_id == scope.customer_id,
                ImageJobRow.actor_subject == scope.subject,
                ImageJobRow.client_request_id == request_id,
            )
        )
        if previous is not None:
            if previous.request_fingerprint != fingerprint:
                raise AssetError("ASSET_CONFLICT")
            return _view(previous, replayed=True)
        now = await self._clock(session)
        total, recent, active = (
            await session.execute(
                select(
                    func.count(),
                    func.count().filter(ImageJobRow.created_at >= now - timedelta(days=1)),
                    func.count().filter(ImageJobRow.status.in_(["queued", "running"])),
                ).where(ImageJobRow.tenant_id == scope.tenant_id)
            )
        ).one()
        if total >= 10000 or recent >= 20 or active >= 4:
            raise AssetError("ASSET_CAPACITY_EXCEEDED")
        await self._inputs(session, scope, input)
        await self._output_capacity(session, scope.tenant_id)
        asset = ImageAssetRow(
            tenant_id=scope.tenant_id,
            id=uuid4(),
            customer_id=scope.customer_id,
            actor_subject=scope.subject,
            client_request_id=uuid4(),
            request_fingerprint=fingerprint,
            blob_id=uuid4(),
            status="pending",
            source="generated" if input.operation == "generate" else "edited",
            media_type={"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}[
                input.output_format
            ],
            byte_size=_OUTPUT_BYTES,
            sha256="0" * 64,
            width=1,
            height=1,
            created_at=now,
            lease_expires_at=now + timedelta(minutes=20),
        )
        session.add(asset)
        await session.flush()
        session.add(
            ImageBlobAttemptRow(
                tenant_id=scope.tenant_id,
                blob_id=asset.blob_id,
                asset_id=asset.id,
                byte_size=_OUTPUT_BYTES,
                created_at=now,
            )
        )
        row = ImageJobRow(
            tenant_id=scope.tenant_id,
            id=uuid4(),
            customer_id=scope.customer_id,
            actor_subject=scope.subject,
            client_request_id=request_id,
            request_fingerprint=fingerprint,
            trace_id=trace_id,
            asset_id=asset.id,
            model=model,
            input_snapshot=input.model_dump(mode="json"),
            status="queued",
            created_at=now,
        )
        session.add(row)
        await session.flush()
        return _view(row)

    async def _owned(
        self, session: AsyncSession, scope: AssetScope, job_id: UUID, *, lock: bool = False
    ) -> ImageJobRow:
        await self._assets._authorize(session, scope)
        row = await session.get(ImageJobRow, (scope.tenant_id, job_id), with_for_update=lock)
        if (
            row is None
            or row.customer_id != scope.customer_id
            or row.actor_subject != scope.subject
        ):
            raise AssetError("ASSET_NOT_FOUND")
        return row

    @_safe
    async def get(self, scope: AssetScope, job_id: UUID) -> ImageJobView:
        async with self._assets._transaction() as session:
            return _view(await self._owned(session, scope, job_id))

    @_safe
    async def list(self, scope: AssetScope, *, limit: int = 20) -> tuple[ImageJobView, ...]:
        if type(limit) is not int or not 1 <= limit <= 20:
            raise AssetError("INVALID_IMAGE")
        async with self._assets._transaction() as session:
            await self._assets._authorize(session, scope)
            rows = (
                await session.scalars(
                    select(ImageJobRow)
                    .where(
                        ImageJobRow.tenant_id == scope.tenant_id,
                        ImageJobRow.customer_id == scope.customer_id,
                        ImageJobRow.actor_subject == scope.subject,
                    )
                    .order_by(ImageJobRow.created_at.desc(), ImageJobRow.id.desc())
                    .limit(limit)
                )
            ).all()
            return tuple(_view(row) for row in rows)

    async def _stop(
        self, session: AsyncSession, row: ImageJobRow, status: str, code: str, now: datetime
    ) -> None:
        row.status, row.error_code, row.finished_at, row.lease_expires_at = status, code, now, None
        asset = await session.get(
            ImageAssetRow, (row.tenant_id, row.asset_id), with_for_update=True
        )
        if asset is not None and asset.status == "pending":
            asset.status, asset.lease_expires_at = "failed", None

    @_safe
    async def cancel(self, scope: AssetScope, job_id: UUID) -> ImageJobView:
        async with self._assets._transaction() as session:
            row = await self._owned(session, scope, job_id, lock=True)
            if row.status not in _TERMINAL:
                await self._stop(session, row, "cancelled", "cancelled", await self._clock(session))
            return _view(row)

    @_safe
    async def claim(self, model: str) -> ImageJobClaim | None:
        async with self._assets._transaction() as session:
            running = aliased(ImageJobRow)
            selected = await session.scalar(
                select(ImageJobRow)
                .where(
                    ImageJobRow.status == "queued",
                    ~select(running.id)
                    .where(running.tenant_id == ImageJobRow.tenant_id, running.status == "running")
                    .exists(),
                )
                .order_by(ImageJobRow.created_at, ImageJobRow.tenant_id, ImageJobRow.id)
                .limit(1)
            )
            if selected is None:
                return None
            scope = _scope(selected)
            permitted = True
            try:
                await self._assets._authorize(session, scope)
            except AssetError:
                permitted = False
            locked = await session.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": "image-assets:" + str(scope.tenant_id)},
            )
            if not locked:
                return None
            # Re-read under the row lock; another worker may have claimed since selection.
            row = await session.scalar(
                select(ImageJobRow)
                .where(
                    ImageJobRow.tenant_id == scope.tenant_id,
                    ImageJobRow.id == selected.id,
                    ImageJobRow.status == "queued",
                )
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
            if row is None:
                return None
            if await session.scalar(
                select(ImageJobRow.id)
                .where(ImageJobRow.tenant_id == scope.tenant_id, ImageJobRow.status == "running")
                .limit(1)
            ):
                return None
            now = await self._clock(session)
            if not permitted or row.model != model or row.created_at <= now - timedelta(minutes=15):
                code = (
                    "permission_revoked"
                    if not permitted
                    else "configuration_changed"
                    if row.model != model
                    else "queue_expired"
                )
                await self._stop(session, row, "failed", code, now)
                return None
            input = ImageJobInput.model_validate(row.input_snapshot)
            try:
                inputs = await self._inputs(session, scope, input)
            except AssetError:
                await self._stop(session, row, "failed", "invalid_request", now)
                return None
            asset = await session.get(
                ImageAssetRow, (row.tenant_id, row.asset_id), with_for_update=True
            )
            if asset is None or asset.status != "pending":
                await self._stop(session, row, "interrupted", "interrupted", now)
                return None
            row.status, row.started_at = "running", now
            row.lease_expires_at = now + timedelta(seconds=240)
            asset.lease_expires_at = row.lease_expires_at
            return ImageJobClaim(_view(row), scope, BlobKey(row.tenant_id, asset.blob_id), inputs)

    @_safe
    async def running(self, claim: ImageJobClaim) -> bool:
        async with self._assets._transaction() as session:
            row = await session.get(ImageJobRow, (claim.scope.tenant_id, claim.job.job_id))
            return bool(
                row is not None
                and row.status == "running"
                and row.lease_expires_at is not None
                and row.lease_expires_at > await self._clock(session)
            )

    @_safe
    async def finish(self, claim: ImageJobClaim, result: ImageResult) -> ImageJobView:
        if (
            result.model != claim.job.model
            or len(result.image.data) > _OUTPUT_BYTES
            or result.width * result.height > 16_000_000
        ):
            raise AssetError("INVALID_IMAGE")
        async with self._assets._transaction() as session:
            await self._assets._authorize(session, claim.scope)
            row = await session.get(
                ImageJobRow, (claim.scope.tenant_id, claim.job.job_id), with_for_update=True
            )
            now = await self._clock(session)
            if (
                row is None
                or row.status != "running"
                or row.lease_expires_at is None
                or row.lease_expires_at <= now
            ):
                raise AssetError("ASSET_UPLOAD_EXPIRED")
            asset = await session.get(
                ImageAssetRow, (row.tenant_id, row.asset_id), with_for_update=True
            )
            if asset is None or asset.status != "pending" or asset.blob_id != claim.output.blob_id:
                raise AssetError("ASSET_UPLOAD_EXPIRED")
            asset.status, asset.ready_at, asset.lease_expires_at = "ready", now, None
            asset.media_type, asset.byte_size = result.image.media_type, len(result.image.data)
            asset.sha256 = hashlib.sha256(result.image.data).hexdigest()
            asset.width, asset.height = result.width, result.height
            attempt = await session.get(
                ImageBlobAttemptRow, (asset.tenant_id, asset.blob_id), with_for_update=True
            )
            if attempt is None or attempt.deleted_at is not None:
                raise AssetError("ASSET_STORAGE_UNAVAILABLE")
            attempt.byte_size = asset.byte_size
            row.status, row.finished_at, row.lease_expires_at = "succeeded", now, None
            row.usage = result.usage.model_dump(mode="json") if result.usage is not None else None
            row.provider_request_id = (
                result.provider_request_id
                if valid_provider_request_id(result.provider_request_id)
                else None
            )
            session.add(
                ImageAssetAuditRow(
                    tenant_id=row.tenant_id,
                    id=uuid4(),
                    asset_id=row.asset_id,
                    actor_subject=row.actor_subject,
                    trace_id=row.trace_id,
                    occurred_at=now,
                )
            )
            await session.flush()
            return _view(row)

    @_safe
    async def fail(
        self,
        claim: ImageJobClaim,
        code: str,
        request_id: str | None = None,
        usage: ImageUsage | None = None,
    ) -> None:
        if code not in _FAILURES:
            code = "storage_unavailable"
        async with self._assets._transaction() as session:
            row = await session.get(
                ImageJobRow, (claim.scope.tenant_id, claim.job.job_id), with_for_update=True
            )
            if row is not None and row.status != "succeeded":
                if usage is not None:
                    row.usage = ImageUsage.model_validate(usage.model_dump()).model_dump(
                        mode="json"
                    )
                if valid_provider_request_id(request_id):
                    row.provider_request_id = request_id
            if row is not None and row.status == "running":
                await self._stop(
                    session,
                    row,
                    "interrupted" if code == "interrupted" else "failed",
                    code,
                    await self._clock(session),
                )

    @_safe
    async def expire(self) -> int:
        async with self._assets._transaction() as session:
            now = await self._clock(session)
            rows = (
                await session.scalars(
                    select(ImageJobRow)
                    .where(
                        or_(
                            (ImageJobRow.status == "queued")
                            & (ImageJobRow.created_at <= now - timedelta(minutes=15)),
                            (ImageJobRow.status == "running")
                            & (ImageJobRow.lease_expires_at <= now),
                        )
                    )
                    .order_by(ImageJobRow.created_at, ImageJobRow.tenant_id, ImageJobRow.id)
                    .limit(50)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for row in rows:
                queued = row.status == "queued"
                await self._stop(
                    session,
                    row,
                    "failed" if queued else "interrupted",
                    "queue_expired" if queued else "interrupted",
                    now,
                )
            return len(rows)
