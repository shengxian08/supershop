"""Trusted actors coordinate private file bytes and transactional image metadata."""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from uuid import UUID

from ecommerce_agent.media.assets import (
    AssetError,
    AssetScope,
    AssetUploadResult,
    AssetView,
    BlobStore,
    ImageAssetRepository,
    UploadNormalizer,
)
from ecommerce_agent.media.contracts import RasterImage
from ecommerce_agent.security.actor import ActorContext


def _scope(actor: ActorContext) -> AssetScope:
    if actor.subject is None or not actor.subject.strip():
        raise AssetError("ASSET_FORBIDDEN")
    return AssetScope(actor.tenant_id, actor.customer_id, actor.subject)


class ImageAssetService:
    def __init__(
        self, repository: ImageAssetRepository, blobs: BlobStore, normalizer: UploadNormalizer
    ) -> None:
        self._repository = repository
        self._blobs = blobs
        self._normalizer = normalizer
        self._uploads = asyncio.Semaphore(2)

    @asynccontextmanager
    async def upload_slot(self, actor: ActorContext) -> AsyncIterator[None]:
        if self._uploads.locked():
            raise AssetError("ASSET_CAPACITY_EXCEEDED")
        async with self._uploads:
            await self._repository.authorize(_scope(actor))
            yield

    async def upload(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        image: RasterImage,
    ) -> AssetUploadResult:
        scope = _scope(actor)
        if not isinstance(client_request_id, UUID) or not isinstance(trace_id, UUID):
            raise AssetError("INVALID_IMAGE")
        if not isinstance(image, RasterImage) or len(image.data) > 10_485_760:
            raise AssetError("INVALID_IMAGE")
        fingerprint = hashlib.sha256(image.media_type.encode() + b"\0" + image.data).hexdigest()
        # Lookup also checks current permissions; revocation blocks old receipts.
        previous = await self._repository.lookup(scope, client_request_id, fingerprint)
        if previous is not None:
            return AssetUploadResult(previous.asset, client_request_id, True)
        async with asyncio.timeout(60):
            normalized = await self._normalizer.normalize(image)
            digest = hashlib.sha256(normalized.image.data).hexdigest()
            ticket = await self._repository.reserve(
                scope, client_request_id, fingerprint, normalized, digest
            )
            if ticket.replayed:
                return AssetUploadResult(ticket.asset, client_request_id, True)
            try:
                await self._blobs.put(ticket.blob, normalized.image.data, digest)
                completed = await self._repository.complete(scope, ticket, trace_id)
            except AssetError:
                with suppress(AssetError):
                    await self._repository.fail(scope, ticket)
                raise
        return AssetUploadResult(completed.asset, client_request_id, False)

    async def metadata(self, *, actor: ActorContext, asset_id: UUID) -> AssetView:
        return (await self._repository.get(_scope(actor), asset_id)).asset

    async def content(self, *, actor: ActorContext, asset_id: UUID) -> RasterImage:
        ticket = await self._repository.get(_scope(actor), asset_id)
        data = await self._blobs.get(ticket.blob, ticket.asset.byte_size, ticket.asset.sha256)
        return RasterImage(data=data, media_type=ticket.asset.media_type)

    async def published_content(
        self, *, actor: ActorContext, product_id: UUID, asset_id: UUID
    ) -> RasterImage:
        ticket = await self._repository.get_published(actor.tenant_id, product_id, asset_id)
        data = await self._blobs.get(ticket.blob, ticket.asset.byte_size, ticket.asset.sha256)
        return RasterImage(data=data, media_type=ticket.asset.media_type)
