"""A leased upload cannot become visible before bytes and permission revalidation complete."""

from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    ImageAssetAuditRow,
    ImageAssetRow,
    ImageBlobAttemptRow,
    ProductRow,
)
from ecommerce_agent.media.assets import (
    AssetError,
    AssetScope,
    AssetTicket,
    AssetView,
    BlobKey,
    NormalizedUpload,
)
from ecommerce_agent.media.contracts import ImageMediaType


def _safe[**P, T](operation: Callable[P, Awaitable[T]]) -> Callable[P, Coroutine[Any, Any, T]]:
    @wraps(operation)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await operation(*args, **kwargs)
        except (SQLAlchemyError, OSError):
            pass
        raise AssetError("ASSET_STORAGE_UNAVAILABLE")

    return wrapped


def _ticket(row: ImageAssetRow, *, replayed: bool = False) -> AssetTicket:
    return AssetTicket(
        AssetView(
            row.id,
            cast(ImageMediaType, row.media_type),
            row.byte_size,
            row.sha256,
            row.width,
            row.height,
            cast(Any, row.source),
            row.created_at,
        ),
        BlobKey(row.tenant_id, row.blob_id),
        replayed,
    )


class PostgresImageAssetRepository:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        *,
        max_assets: int = 10000,
        max_bytes: int = 1_073_741_824,
    ) -> None:
        if (
            type(max_assets) is not int
            or not 1 <= max_assets <= 100000
            or type(max_bytes) is not int
            or not 1 <= max_bytes <= 1_099_511_627_776
        ):
            raise ValueError("Invalid image capacity.")
        self._factory = factory
        self._max_assets, self._max_bytes = max_assets, max_bytes

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        async with self._factory.begin() as session:
            await session.execute(text("SET LOCAL statement_timeout = '5s'"))
            await session.execute(text("SET LOCAL lock_timeout = '3s'"))
            yield session

    async def _authorize(self, session: AsyncSession, scope: AssetScope) -> None:
        grant = await session.scalar(
            select(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == scope.tenant_id,
                CatalogMembershipRow.customer_id == scope.customer_id,
                CatalogMembershipRow.actor_subject == scope.subject,
            )
            .with_for_update(read=True)
        )
        if (
            grant is None
            or not grant.is_active
            or grant.role not in {"catalog_manager", "catalog_editor"}
        ):
            raise AssetError("ASSET_FORBIDDEN")

    @_safe
    async def authorize(self, scope: AssetScope) -> None:
        async with self._transaction() as session:
            await self._authorize(session, scope)

    async def _request(
        self, session: AsyncSession, scope: AssetScope, request_id: UUID
    ) -> ImageAssetRow | None:
        return cast(
            ImageAssetRow | None,
            await session.scalar(
                select(ImageAssetRow)
                .where(
                    ImageAssetRow.tenant_id == scope.tenant_id,
                    ImageAssetRow.customer_id == scope.customer_id,
                    ImageAssetRow.actor_subject == scope.subject,
                    ImageAssetRow.client_request_id == request_id,
                )
                .with_for_update()
            ),
        )

    def _existing(
        self, row: ImageAssetRow | None, fingerprint: str, now: datetime
    ) -> AssetTicket | None:
        if row is None:
            return None
        if row.request_fingerprint != fingerprint:
            raise AssetError("ASSET_CONFLICT")
        if row.status == "ready":
            return _ticket(row, replayed=True)
        if (
            row.status == "pending"
            and row.lease_expires_at is not None
            and row.lease_expires_at > now
        ):
            raise AssetError("ASSET_IN_PROGRESS")
        return None

    @_safe
    async def lookup(
        self, scope: AssetScope, request_id: UUID, fingerprint: str
    ) -> AssetTicket | None:
        async with self._transaction() as session:
            await self._authorize(session, scope)
            now = cast(datetime, await session.scalar(select(func.clock_timestamp())))
            return self._existing(await self._request(session, scope, request_id), fingerprint, now)

    @_safe
    async def reserve(
        self,
        scope: AssetScope,
        request_id: UUID,
        fingerprint: str,
        image: NormalizedUpload,
        digest: str,
    ) -> AssetTicket:
        async with self._transaction() as session:
            await self._authorize(session, scope)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": "image-assets:" + str(scope.tenant_id)},
            )
            now = cast(datetime, await session.scalar(select(func.clock_timestamp())))
            row = await self._request(session, scope, request_id)
            previous = self._existing(row, fingerprint, now)
            if previous is not None:
                return previous
            # Expired requests cannot publish; physical bytes retain quota until retirement.
            await session.execute(
                update(ImageAssetRow)
                .where(
                    ImageAssetRow.tenant_id == scope.tenant_id,
                    ImageAssetRow.status == "pending",
                    ImageAssetRow.lease_expires_at <= now,
                )
                .values(status="failed", lease_expires_at=None)
            )
            count = await session.scalar(
                select(func.count())
                .select_from(ImageAssetRow)
                .where(ImageAssetRow.tenant_id == scope.tenant_id)
            )
            attempts = await session.scalar(
                select(func.count())
                .select_from(ImageBlobAttemptRow)
                .where(ImageBlobAttemptRow.tenant_id == scope.tenant_id)
            )
            size = await session.scalar(
                select(func.coalesce(func.sum(ImageBlobAttemptRow.byte_size), 0)).where(
                    ImageBlobAttemptRow.tenant_id == scope.tenant_id,
                    ImageBlobAttemptRow.deleted_at.is_(None),
                )
            )
            if (
                (row is None and (count or 0) >= self._max_assets)
                or (attempts or 0) >= 2 * self._max_assets
                or (size or 0) + len(image.image.data) > self._max_bytes
            ):
                raise AssetError("ASSET_CAPACITY_EXCEEDED")
            if row is None:
                row = ImageAssetRow(
                    tenant_id=scope.tenant_id,
                    id=uuid4(),
                    customer_id=scope.customer_id,
                    actor_subject=scope.subject,
                    client_request_id=request_id,
                    request_fingerprint=fingerprint,
                    source="upload",
                    created_at=now,
                )
                session.add(row)
            row.status = "pending"
            row.blob_id = uuid4()
            row.lease_expires_at = now + timedelta(seconds=90)
            row.media_type = image.image.media_type
            row.byte_size = len(image.image.data)
            row.width = image.width
            row.height = image.height
            row.sha256 = digest
            await session.flush()
            session.add(
                ImageBlobAttemptRow(
                    tenant_id=scope.tenant_id,
                    blob_id=row.blob_id,
                    asset_id=row.id,
                    byte_size=row.byte_size,
                    created_at=now,
                )
            )
            await session.flush()
            return _ticket(row)

    @_safe
    async def complete(self, scope: AssetScope, ticket: AssetTicket, trace_id: UUID) -> AssetTicket:
        async with self._transaction() as session:
            await self._authorize(session, scope)
            row = await session.get(
                ImageAssetRow, (scope.tenant_id, ticket.asset.asset_id), with_for_update=True
            )
            now = cast(datetime, await session.scalar(select(func.clock_timestamp())))
            if (
                row is None
                or row.customer_id != scope.customer_id
                or row.actor_subject != scope.subject
                or row.status != "pending"
                or row.blob_id != ticket.blob.blob_id
                or row.lease_expires_at is None
                or row.lease_expires_at <= now
            ):
                raise AssetError("ASSET_UPLOAD_EXPIRED")
            row.status = "ready"
            row.ready_at = now
            row.lease_expires_at = None
            session.add(
                ImageAssetAuditRow(
                    tenant_id=scope.tenant_id,
                    id=uuid4(),
                    asset_id=row.id,
                    actor_subject=scope.subject,
                    trace_id=trace_id,
                    occurred_at=now,
                )
            )
            await session.flush()
            return _ticket(row)

    @_safe
    async def fail(self, scope: AssetScope, ticket: AssetTicket) -> None:
        async with self._transaction() as session:
            await session.execute(
                update(ImageAssetRow)
                .where(
                    ImageAssetRow.tenant_id == scope.tenant_id,
                    ImageAssetRow.id == ticket.asset.asset_id,
                    ImageAssetRow.customer_id == scope.customer_id,
                    ImageAssetRow.actor_subject == scope.subject,
                    ImageAssetRow.blob_id == ticket.blob.blob_id,
                    ImageAssetRow.status == "pending",
                )
                .values(status="failed", lease_expires_at=None)
            )

    @_safe
    async def get(self, scope: AssetScope, asset_id: UUID) -> AssetTicket:
        async with self._transaction() as session:
            await self._authorize(session, scope)
            row = await session.get(ImageAssetRow, (scope.tenant_id, asset_id))
            if row is None or row.status != "ready":
                raise AssetError("ASSET_NOT_FOUND")
            return _ticket(row)

    @_safe
    async def cleanup_candidates(self, *, limit: int = 50) -> tuple[BlobKey, ...]:
        """Operator-only bounded scan; retries never reuse an old blob identifier."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid cleanup batch size.")
        async with self._transaction() as session:
            now = cast(datetime, await session.scalar(select(func.clock_timestamp())))
            expired = (
                await session.scalars(
                    select(ImageAssetRow)
                    .where(
                        ImageAssetRow.status == "pending",
                        ImageAssetRow.lease_expires_at <= now,
                    )
                    .order_by(
                        ImageAssetRow.lease_expires_at, ImageAssetRow.tenant_id, ImageAssetRow.id
                    )
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for asset in expired:
                asset.status = "failed"
                asset.lease_expires_at = None
            await session.flush()
            active = (
                select(ImageAssetRow.id)
                .where(
                    ImageAssetRow.tenant_id == ImageBlobAttemptRow.tenant_id,
                    ImageAssetRow.blob_id == ImageBlobAttemptRow.blob_id,
                    ImageAssetRow.status.in_(["pending", "ready"]),
                )
                .exists()
            )
            rows = (
                await session.scalars(
                    select(ImageBlobAttemptRow)
                    .where(
                        ImageBlobAttemptRow.deleted_at.is_(None),
                        ImageBlobAttemptRow.created_at <= now - timedelta(minutes=10),
                        ~active,
                    )
                    .order_by(
                        ImageBlobAttemptRow.created_at,
                        ImageBlobAttemptRow.tenant_id,
                        ImageBlobAttemptRow.blob_id,
                    )
                    .limit(limit)
                )
            ).all()
            return tuple(BlobKey(row.tenant_id, row.blob_id) for row in rows)

    @_safe
    async def get_published(self, tenant_id: UUID, product_id: UUID, asset_id: UUID) -> AssetTicket:
        async with self._transaction() as session:
            row = await session.scalar(select(ImageAssetRow).join(ProductRow,
                ProductRow.tenant_id == ImageAssetRow.tenant_id).where(
                ProductRow.tenant_id == tenant_id, ProductRow.id == product_id,
                ProductRow.is_active.is_(True), ProductRow.archived_at.is_(None),
                ProductRow.images.contains([{"asset_id": str(asset_id)}]),
                ImageAssetRow.id == asset_id, ImageAssetRow.status == "ready",
            ))
            if row is None:
                raise AssetError("ASSET_NOT_FOUND")
            return _ticket(row)

    @_safe
    async def mark_retired(self, key: BlobKey) -> None:
        """Release physical quota only after the file store installs its permanent fence."""
        async with self._transaction() as session:
            active = await session.scalar(
                select(ImageAssetRow.id).where(
                    ImageAssetRow.tenant_id == key.tenant_id,
                    ImageAssetRow.blob_id == key.blob_id,
                    ImageAssetRow.status.in_(["pending", "ready"]),
                )
            )
            if active is not None:
                raise AssetError("ASSET_CONFLICT")
            await session.execute(
                update(ImageBlobAttemptRow)
                .where(
                    ImageBlobAttemptRow.tenant_id == key.tenant_id,
                    ImageBlobAttemptRow.blob_id == key.blob_id,
                    ImageBlobAttemptRow.deleted_at.is_(None),
                )
                .values(deleted_at=func.clock_timestamp())
            )
