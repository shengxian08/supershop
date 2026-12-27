"""Asset identity and storage contracts contain no file paths or HTTP implementation."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from ecommerce_agent.media.contracts import RasterImage

type AssetErrorCode = Literal[
    "INVALID_IMAGE",
    "ASSET_FORBIDDEN",
    "ASSET_AUTHENTICATION_REQUIRED",
    "IMAGE_MODEL_UNAVAILABLE",
    "ASSET_NOT_FOUND",
    "ASSET_CONFLICT",
    "ASSET_IN_PROGRESS",
    "ASSET_CAPACITY_EXCEEDED",
    "ASSET_STORAGE_UNAVAILABLE",
    "ASSET_UPLOAD_EXPIRED",
    "ASSET_TIMEOUT",
]


class AssetError(Exception):
    def __init__(self, code: AssetErrorCode) -> None:
        self.code = code
        super().__init__("Image asset operation failed.")


def require_digest(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch("[0-9a-f]{64}", value) is None:
        raise AssetError("INVALID_IMAGE")


@dataclass(frozen=True, slots=True)
class BlobKey:
    tenant_id: UUID
    blob_id: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, UUID) or not isinstance(self.blob_id, UUID):
            raise AssetError("INVALID_IMAGE")


@dataclass(frozen=True, slots=True)
class NormalizedUpload:
    image: RasterImage = field(repr=False)
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class AssetView:
    asset_id: UUID
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    byte_size: int
    sha256: str
    width: int
    height: int
    source: Literal["upload", "generated", "edited"]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AssetTicket:
    asset: AssetView
    blob: BlobKey = field(repr=False)
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class AssetUploadResult:
    asset: AssetView
    client_request_id: UUID
    replayed: bool


@dataclass(frozen=True, slots=True)
class AssetScope:
    tenant_id: UUID
    customer_id: UUID
    subject: str


class ImageAssetRepository(Protocol):
    async def authorize(self, scope: AssetScope) -> None: ...

    async def lookup(
        self, scope: AssetScope, request_id: UUID, fingerprint: str
    ) -> AssetTicket | None: ...

    async def reserve(
        self,
        scope: AssetScope,
        request_id: UUID,
        fingerprint: str,
        image: NormalizedUpload,
        digest: str,
    ) -> AssetTicket: ...

    async def complete(
        self, scope: AssetScope, ticket: AssetTicket, trace_id: UUID
    ) -> AssetTicket: ...

    async def fail(self, scope: AssetScope, ticket: AssetTicket) -> None: ...

    async def get(self, scope: AssetScope, asset_id: UUID) -> AssetTicket: ...

    async def get_published(
        self, tenant_id: UUID, product_id: UUID, asset_id: UUID
    ) -> AssetTicket: ...


class UploadNormalizer(Protocol):
    async def normalize(self, image: RasterImage) -> NormalizedUpload: ...


class BlobStore(Protocol):
    async def put(self, key: BlobKey, data: bytes, digest: str) -> None: ...

    async def get(self, key: BlobKey, size: int, digest: str) -> bytes: ...

    async def retire(self, key: BlobKey) -> None: ...
