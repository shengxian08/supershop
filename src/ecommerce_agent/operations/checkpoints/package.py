"""A deliberately small USTAR subset: regular allowlisted members, no link/PAX extraction."""

import hashlib
import io
import re
import tarfile
from pathlib import Path
from typing import BinaryIO

from ecommerce_agent.operations.checkpoints.archive import CHUNK, regular, unpublished
from ecommerce_agent.operations.checkpoints.contracts import (
    MAX_BYTES,
    MAX_FILES,
    MAX_MANIFEST_BYTES,
    CheckpointError,
    CheckpointManifest,
    FileEntry,
)

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_IMAGE = re.compile(rf"^images/{_UUID}/{_UUID}(?:\.blob|\.lock|\.retired|\.[a-z0-9_]+\.tmp)$")


def allowed_path(path: str) -> bool:
    return path in {"database.dump", "images/.checkpoint.lock"} or bool(_IMAGE.fullmatch(path))


def validate_manifest(value: CheckpointManifest) -> None:
    paths = [entry.path for entry in value.files]
    if paths[0] != "database.dump" or len(set(paths)) != len(paths):
        raise CheckpointError()
    if any(not allowed_path(p) for p in paths):
        raise CheckpointError()
    if any(
        not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name)
        or type(count) is not int
        or not 0 <= count <= 2**53 - 1
        for name, count in value.table_counts.items()
    ):
        raise CheckpointError()
    if (
        len(value.table_counts) > 1000
        or sum(item.size + 1024 for item in value.files) + MAX_MANIFEST_BYTES > MAX_BYTES
    ):
        raise CheckpointError("CHECKPOINT_CAPACITY")
    if any(item.path.startswith("images/") and item.size > 16777216 for item in value.files):
        raise CheckpointError("CHECKPOINT_CAPACITY")


def digest(path: Path) -> FileEntry:
    regular(path)
    size, hasher = 0, hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(CHUNK):
            size += len(chunk)
            if size > MAX_BYTES:
                raise CheckpointError("CHECKPOINT_CAPACITY")
            hasher.update(chunk)
    return FileEntry(path=path.name, size=size, sha256=hasher.hexdigest())


def pack(source: Path, manifest: CheckpointManifest, destination: Path) -> None:
    try:
        validate_manifest(manifest)
        data = manifest.model_dump_json().encode()
        if len(data) > MAX_MANIFEST_BYTES:
            raise CheckpointError("CHECKPOINT_CAPACITY")
        with (
            unpublished(destination) as file,
            tarfile.open(fileobj=file, mode="w", format=tarfile.USTAR_FORMAT) as tar,
        ):
            header = tarfile.TarInfo("manifest.json")
            header.size, header.mode = len(data), 0o600
            tar.addfile(header, io.BytesIO(data))
            for item in manifest.files:
                path = source / item.path
                observed = digest(path)
                if (observed.size, observed.sha256) != (item.size, item.sha256):
                    raise CheckpointError("CHECKPOINT_INCONSISTENT")
                header = tarfile.TarInfo(item.path)
                header.size, header.mode = item.size, 0o600
                with path.open("rb") as incoming:
                    tar.addfile(header, incoming)
            if file.tell() > MAX_BYTES - 10240:
                raise CheckpointError("CHECKPOINT_CAPACITY")
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError() from None


def _header(file: BinaryIO) -> tarfile.TarInfo | None:
    data = file.read(512)
    if data == bytes(512):
        if file.read(512) != bytes(512):
            raise CheckpointError()
        while chunk := file.read(CHUNK):
            if any(chunk):
                raise CheckpointError()
        return None
    if len(data) != 512:
        raise CheckpointError()
    item = tarfile.TarInfo.frombuf(data, "utf-8", "strict")
    if item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or not 0 <= item.size <= MAX_BYTES:
        raise CheckpointError()
    return item


def _padding(file: BinaryIO, size: int) -> None:
    length = (-size) % 512
    if file.read(length) != bytes(length):
        raise CheckpointError()


def unpack(source: Path, destination: Path) -> CheckpointManifest:
    try:
        regular(source)
        if source.stat().st_size > MAX_BYTES:
            raise CheckpointError("CHECKPOINT_CAPACITY")
        if destination.exists() or destination.is_symlink():
            raise CheckpointError("CHECKPOINT_TARGET_EXISTS")
        parent = destination.parent.absolute()
        if any(p.is_symlink() or p.is_junction() for p in (parent, *parent.parents)):
            raise CheckpointError("CHECKPOINT_UNSAFE_PATH")
        destination.mkdir(mode=0o700)
        with source.open("rb") as file:
            header = _header(file)
            if (
                header is None
                or header.name != "manifest.json"
                or not 0 < header.size <= MAX_MANIFEST_BYTES
            ):
                raise CheckpointError()
            manifest = CheckpointManifest.model_validate_json(file.read(header.size))
            validate_manifest(manifest)
            _padding(file, header.size)
            if len(manifest.files) > MAX_FILES:
                raise CheckpointError("CHECKPOINT_CAPACITY")
            for entry in manifest.files:
                item = _header(file)
                if item is None or item.name != entry.path or item.size != entry.size:
                    raise CheckpointError()
                path = destination / entry.path
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                hasher, remaining = hashlib.sha256(), entry.size
                with unpublished(path) as output:
                    while remaining:
                        chunk = file.read(min(CHUNK, remaining))
                        if not chunk:
                            raise CheckpointError()
                        remaining -= len(chunk)
                        hasher.update(chunk)
                        output.write(chunk)
                    if hasher.hexdigest() != entry.sha256:
                        raise CheckpointError("CHECKPOINT_INCONSISTENT")
                _padding(file, entry.size)
            if _header(file) is not None:
                raise CheckpointError()
        return manifest
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError() from None
