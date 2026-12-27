"""Portfolio image reads may burst without weakening the default blob limits."""

import asyncio
import hashlib
import threading
from pathlib import Path
from uuid import uuid4

import pytest

from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.media.assets import AssetError, BlobKey


async def _stored_blob(store: FileBlobStore) -> tuple[BlobKey, bytes, str]:
    key = BlobKey(uuid4(), uuid4())
    data = b"a private published product image"
    digest = hashlib.sha256(data).hexdigest()
    await store.put(key, data, digest)
    return key, data, digest


@pytest.mark.parametrize("read_concurrency", [0, -1, False, True, 33])
def test_rejects_invalid_portfolio_read_capacity(
    tmp_path: Path, read_concurrency: int,
) -> None:
    with pytest.raises(ValueError, match="read concurrency"):
        FileBlobStore(tmp_path, read_concurrency=read_concurrency)


@pytest.mark.asyncio
async def test_portfolio_store_can_read_twelve_published_images_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FileBlobStore(tmp_path, read_concurrency=12)
    key, data, digest = await _stored_blob(store)
    original = store._get
    reading, release = threading.Event(), threading.Event()

    def held_read(blob: BlobKey, size: int, sha256: str) -> bytes:
        reading.set()
        assert release.wait(5)
        return original(blob, size, sha256)

    monkeypatch.setattr(store, "_get", held_read)
    tasks = [asyncio.create_task(store.get(key, len(data), digest)) for _ in range(12)]
    try:
        assert await asyncio.to_thread(reading.wait, 5)
        # All requests have reached the limiter while one disk read is held.
        await asyncio.sleep(0.05)
        assert not [task for task in tasks if task.done()]
    finally:
        release.set()
    assert await asyncio.gather(*tasks) == [data] * 12


@pytest.mark.asyncio
async def test_default_store_still_limits_parallel_reads_to_four(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FileBlobStore(tmp_path)
    key, data, digest = await _stored_blob(store)
    original = store._get
    reading, release = threading.Event(), threading.Event()

    def held_read(blob: BlobKey, size: int, sha256: str) -> bytes:
        reading.set()
        assert release.wait(5)
        return original(blob, size, sha256)

    monkeypatch.setattr(store, "_get", held_read)
    tasks = [asyncio.create_task(store.get(key, len(data), digest)) for _ in range(5)]
    try:
        assert await asyncio.to_thread(reading.wait, 5)
        await asyncio.sleep(0.05)
        assert sum(task.done() for task in tasks) == 1
    finally:
        release.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert sum(result == data for result in results) == 4
    assert [result.code for result in results if isinstance(result, AssetError)] == [
        "ASSET_CAPACITY_EXCEEDED"
    ]


@pytest.mark.asyncio
async def test_portfolio_read_capacity_keeps_four_write_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FileBlobStore(tmp_path, read_concurrency=12)
    original = store._put
    writing, release = threading.Event(), threading.Event()
    keys = [BlobKey(uuid4(), uuid4()) for _ in range(5)]
    data = b"a private product image"
    digest = hashlib.sha256(data).hexdigest()

    def held_write(blob: BlobKey, image: bytes, sha256: str) -> None:
        writing.set()
        assert release.wait(5)
        original(blob, image, sha256)

    monkeypatch.setattr(store, "_put", held_write)
    tasks = [asyncio.create_task(store.put(key, data, digest)) for key in keys]
    try:
        assert await asyncio.to_thread(writing.wait, 5)
        await asyncio.sleep(0.05)
        assert sum(task.done() for task in tasks) == 1
    finally:
        release.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert sum(result is None for result in results) == 4
    assert [result.code for result in results if isinstance(result, AssetError)] == [
        "ASSET_CAPACITY_EXCEEDED"
    ]
