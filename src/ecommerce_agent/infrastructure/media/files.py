"""Private immutable files addressed by UUIDs; no user filename or static mount."""

import hashlib
import os
import tempfile
from contextlib import suppress
from pathlib import Path

from ecommerce_agent.infrastructure.media.concurrency import BoundedBlockingWork
from ecommerce_agent.infrastructure.media.file_lock import blob_lock
from ecommerce_agent.media.assets import AssetError, BlobKey, require_digest


def _comparison_path(path: Path) -> Path:
    # Windows can return the extended-length spelling while another thread is
    # creating a path. Normalize that spelling, not any directory components.
    value = str(path)
    if os.name == "nt" and value.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + value[8:])
    if os.name == "nt" and value.startswith("\\\\?\\"):
        return Path(value[4:])
    return path


class FileBlobStore:
    def __init__(self, directory: Path, *, read_concurrency: int | None = None) -> None:
        root = directory.resolve(strict=True)
        if not root.is_dir() or directory.is_symlink():
            raise ValueError("Invalid private image directory.")
        if read_concurrency is not None and (
            type(read_concurrency) is not int or not 1 <= read_concurrency <= 32
        ):
            raise ValueError("Invalid read concurrency.")
        self._root = root
        self._work = BoundedBlockingWork(4)
        self._read_work = (
            self._work if read_concurrency is None else BoundedBlockingWork(read_concurrency)
        )

    def _path(self, key: BlobKey) -> Path:
        if not isinstance(key, BlobKey):
            raise AssetError("INVALID_IMAGE")
        parent = self._root / str(key.tenant_id)
        target = parent / (str(key.blob_id) + ".blob")
        inside = _comparison_path(target.resolve()).is_relative_to(_comparison_path(self._root))
        if parent.is_symlink() or target.is_symlink() or not inside:
            raise AssetError("ASSET_STORAGE_UNAVAILABLE")
        return target

    async def put(self, key: BlobKey, data: bytes, digest: str) -> None:
        require_digest(digest)
        if type(data) is not bytes or not 0 < len(data) <= 16_777_216:
            raise AssetError("INVALID_IMAGE")
        if hashlib.sha256(data).hexdigest() != digest:
            raise AssetError("INVALID_IMAGE")
        await self._work.run(self._put, key, data, digest)

    def _put(self, key: BlobKey, data: bytes, digest: str) -> None:
        try:
            with blob_lock(self._root / ".checkpoint.lock"):
                self._put_frozen(key, data, digest)
        except OSError:
            raise AssetError("ASSET_STORAGE_UNAVAILABLE") from None

    def _put_frozen(self, key: BlobKey, data: bytes, digest: str) -> None:
        try:
            target = self._path(key)
            target.parent.mkdir(mode=0o700, exist_ok=True)
            self._sync_directory(self._root)
            with blob_lock(target.with_suffix(".lock")):
                if target.with_suffix(".retired").exists():
                    raise OSError("Blob was retired.")
                self._write_locked(key, target, data, digest)
            return
        except (OSError, AssetError):
            pass
        raise AssetError("ASSET_STORAGE_UNAVAILABLE")

    @staticmethod
    def _sync_directory(path: Path) -> None:
        if os.name != "nt":
            descriptor = os.open(path, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def _write_locked(self, key: BlobKey, target: Path, data: bytes, digest: str) -> None:
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=str(key.blob_id) + ".", suffix=".tmp", delete=False
            ) as file:
                temporary = Path(file.name)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                if self._get(key, len(data), digest) != data:
                    raise AssetError("ASSET_STORAGE_UNAVAILABLE") from None
            self._sync_directory(target.parent)
            return
        except (OSError, AssetError):
            pass
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
        raise AssetError("ASSET_STORAGE_UNAVAILABLE")

    async def retire(self, key: BlobKey) -> None:
        await self._work.run(self._retire, key)

    def _retire(self, key: BlobKey) -> None:
        try:
            with blob_lock(self._root / ".checkpoint.lock"):
                self._retire_frozen(key)
        except OSError:
            raise AssetError("ASSET_STORAGE_UNAVAILABLE") from None

    def _retire_frozen(self, key: BlobKey) -> None:
        try:
            target = self._path(key)
            target.parent.mkdir(mode=0o700, exist_ok=True)
            self._sync_directory(self._root)
            with blob_lock(target.with_suffix(".lock")):
                marker = target.with_suffix(".retired")
                if marker.is_symlink():
                    raise OSError("Invalid retirement marker.")
                with marker.open("ab") as file:
                    file.flush()
                    os.fsync(file.fileno())
                target.unlink(missing_ok=True)
                for temporary in target.parent.glob(str(key.blob_id) + ".*.tmp"):
                    temporary.unlink(missing_ok=True)
                self._sync_directory(target.parent)
            return
        except (OSError, AssetError):
            pass
        raise AssetError("ASSET_STORAGE_UNAVAILABLE")

    async def get(self, key: BlobKey, size: int, digest: str) -> bytes:
        require_digest(digest)
        if type(size) is not int or not 0 < size <= 16_777_216:
            raise AssetError("INVALID_IMAGE")
        return await self._read_work.run(self._get, key, size, digest)

    def _get(self, key: BlobKey, size: int, digest: str) -> bytes:
        try:
            path = self._path(key)
            with path.open("rb") as file:
                if os.fstat(file.fileno()).st_size != size:
                    raise ValueError
                data = file.read(size + 1)
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError
            return data
        except (ValueError, OSError):
            pass
        raise AssetError("ASSET_STORAGE_UNAVAILABLE")
