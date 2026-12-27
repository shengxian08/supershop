import asyncio
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from ecommerce_agent.infrastructure.media.file_lock import blob_lock
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.media.assets import BlobKey
from ecommerce_agent.operations.checkpoints.files import copy_storage


def test_restore_flushes_each_file_and_refuses_existing_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import stat

    import ecommerce_agent.operations.checkpoints.files as files

    source = tmp_path / "source"
    source.mkdir()
    (source / "one").write_bytes(b"one")
    (source / "two").write_bytes(b"two")
    flushed = []
    original = os.fsync

    def flush(fd: int) -> None:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            flushed.append(os.fstat(fd).st_size)
        original(fd)

    monkeypatch.setattr(os, "fsync", flush)
    directories: list[Path] = []
    monkeypatch.setattr(files, "sync_directory", directories.append)
    target = tmp_path / "target"
    files.restore_storage(source, target)
    assert sorted(flushed) == [3, 3]
    assert directories == [target, tmp_path]
    assert (target / "one").read_bytes() == b"one"
    with pytest.raises(FileExistsError):
        files.restore_storage(source, target)
    assert (target / "two").read_bytes() == b"two"


@pytest.mark.asyncio
async def test_checkpoint_lock_fences_writes_and_retirement(tmp_path: Path) -> None:
    store, key = FileBlobStore(tmp_path), BlobKey(uuid4(), uuid4())
    data = b"PRIVATE_IMAGE"
    digest = hashlib.sha256(data).hexdigest()
    await store.put(key, data, digest)
    with blob_lock(tmp_path / ".checkpoint.lock"):
        retirement = asyncio.create_task(store.retire(key))
        await asyncio.sleep(0.1)
        assert not retirement.done()
        assert await store.get(key, len(data), digest) == data
    await retirement
    new = BlobKey(key.tenant_id, uuid4())
    with blob_lock(tmp_path / ".checkpoint.lock"):
        write = asyncio.create_task(store.put(new, data, digest))
        await asyncio.sleep(0.1)
        assert not write.done()
    await write


@pytest.mark.asyncio
async def test_snapshot_preserves_blob_locks_and_retirement_markers(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    store, key = FileBlobStore(source), BlobKey(uuid4(), uuid4())
    data = b"PRIVATE_IMAGE"
    await store.put(key, data, hashlib.sha256(data).hexdigest())
    retired = BlobKey(key.tenant_id, uuid4())
    await store.retire(retired)
    with blob_lock(source / ".checkpoint.lock"):
        entries = copy_storage(source, target)
    assert any(e.path.endswith(".retired") for e in entries)
    assert any(e.path.endswith(".lock") for e in entries)
    assert (
        await FileBlobStore(target / "images").get(key, len(data), hashlib.sha256(data).hexdigest())
        == data
    )
