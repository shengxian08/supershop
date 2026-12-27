"""Private storage inventory. Caller holds .checkpoint.lock for the entire DB+file snapshot."""

import hashlib
import os
import shutil
from pathlib import Path
from uuid import UUID

from ecommerce_agent.operations.checkpoints.archive import (
    CHUNK,
    regular,
    sync_directory,
    unpublished,
)
from ecommerce_agent.operations.checkpoints.contracts import (
    MAX_BYTES,
    MAX_FILES,
    CheckpointError,
    FileEntry,
)
from ecommerce_agent.operations.checkpoints.package import allowed_path


def private_root(path: Path) -> Path:
    absolute = path.absolute()
    if not absolute.is_dir() or any(
        p.is_symlink() or p.is_junction() for p in (absolute, *absolute.parents)
    ):
        raise CheckpointError("CHECKPOINT_UNSAFE_PATH")
    return absolute.resolve(strict=True)


def restore_storage(source: Path, destination: Path) -> None:
    """Copy authenticated staging to a new directory and flush before DB validation commits."""

    def copy(incoming: str, outgoing: str) -> str:
        with Path(incoming).open("rb") as file, unpublished(Path(outgoing)) as output:
            shutil.copyfileobj(file, output, CHUNK)
        return outgoing

    shutil.copytree(source, destination, copy_function=copy)
    sync_directory(destination)
    sync_directory(destination.parent)


def copy_storage(source: Path, destination: Path) -> tuple[FileEntry, ...]:
    root = private_root(source)
    target = destination / "images"
    if target.exists():
        raise CheckpointError("CHECKPOINT_TARGET_EXISTS")
    target.mkdir(mode=0o700)
    entries: list[FileEntry] = []
    total = 0
    scanned = 0

    def copy(path: Path) -> None:
        nonlocal total
        relative = "images/" + path.relative_to(root).as_posix()
        regular(path)
        if not allowed_path(relative) or path.stat().st_size > 16777216:
            raise CheckpointError("CHECKPOINT_UNSAFE_PATH")
        if len(entries) >= MAX_FILES - 1:
            raise CheckpointError("CHECKPOINT_CAPACITY")
        output = destination / relative
        output.parent.mkdir(mode=0o700, exist_ok=True)
        count, digest = 0, hashlib.sha256()
        with path.open("rb") as incoming, unpublished(output) as outgoing:
            while chunk := incoming.read(CHUNK):
                count += len(chunk)
                total += len(chunk)
                if count > 16777216 or total > MAX_BYTES:
                    raise CheckpointError("CHECKPOINT_CAPACITY")
                digest.update(chunk)
                outgoing.write(chunk)
        entries.append(FileEntry(path=relative, size=count, sha256=digest.hexdigest()))

    with os.scandir(root) as children:
        for entry in children:
            scanned += 1
            if scanned > MAX_FILES:
                raise CheckpointError("CHECKPOINT_CAPACITY")
            path = Path(entry.path)
            if entry.name == ".checkpoint.lock":
                # Windows byte-range locks disallow reading the held byte even
                # via another handle in this process. Only its existence matters
                # on a new target; never unlink/replace the live source lock inode.
                regular(path)
                with unpublished(target / entry.name) as output:
                    output.write(b"0")
                entries.append(
                    FileEntry(
                        path="images/.checkpoint.lock",
                        size=1,
                        sha256=hashlib.sha256(b"0").hexdigest(),
                    )
                )
                continue
            try:
                if str(UUID(entry.name)) != entry.name:
                    raise ValueError
            except ValueError:
                raise CheckpointError("CHECKPOINT_UNSAFE_PATH") from None
            if entry.is_symlink() or path.is_junction() or not entry.is_dir(follow_symlinks=False):
                raise CheckpointError("CHECKPOINT_UNSAFE_PATH")
            with os.scandir(path) as files:
                for file in files:
                    scanned += 1
                    if scanned > MAX_FILES:
                        raise CheckpointError("CHECKPOINT_CAPACITY")
                    copy(Path(file.path))
    return tuple(sorted(entries, key=lambda item: item.path))
