import asyncio
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.media.assets import AssetError, BlobKey


@pytest.mark.asyncio
async def test_immutable_blob_roundtrip_concurrency_and_integrity(tmp_path: Path) -> None:
    store = FileBlobStore(tmp_path)
    key = BlobKey(uuid4(), uuid4())
    data = b"validated-raster-bytes"
    digest = hashlib.sha256(data).hexdigest()
    await asyncio.gather(*(store.put(key, data, digest) for _ in range(4)))
    assert await FileBlobStore(tmp_path).get(key, len(data), digest) == data
    with pytest.raises(AssetError):
        await store.put(key, b"conflict", hashlib.sha256(b"conflict").hexdigest())
    with pytest.raises(AssetError):
        await store.get(key, len(data) - 1, digest)
    assert len(list(tmp_path.rglob("*.blob"))) == 1
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.asyncio
async def test_foreign_key_and_invalid_paths_cannot_read_blob(tmp_path: Path) -> None:
    key = BlobKey(uuid4(), uuid4())
    store = FileBlobStore(tmp_path)
    data = b"private"
    digest = hashlib.sha256(data).hexdigest()
    await store.put(key, data, digest)
    with pytest.raises(AssetError) as caught:
        await store.get(BlobKey(uuid4(), key.blob_id), len(data), digest)
    assert caught.value.__context__ is None
    assert str(tmp_path) not in str(caught.value)
    with pytest.raises(AssetError):
        BlobKey("../escape", key.blob_id)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_retired_blob_fences_late_writes_and_survives_store_restart(tmp_path: Path) -> None:
    key = BlobKey(uuid4(), uuid4())
    store = FileBlobStore(tmp_path)
    data = b'private-raster'
    digest = hashlib.sha256(data).hexdigest()
    await store.put(key, data, digest)
    await store.retire(key)
    await store.retire(key)
    with pytest.raises(AssetError):
        await FileBlobStore(tmp_path).put(key, data, digest)
    with pytest.raises(AssetError):
        await store.get(key, len(data), digest)
    assert not list(tmp_path.rglob('*.blob'))
