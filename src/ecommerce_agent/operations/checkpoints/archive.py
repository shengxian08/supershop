"""Authenticated streaming encryption with private staging and no-overwrite publication."""

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, cast

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ecommerce_agent.operations.checkpoints.contracts import MAX_BYTES, CheckpointError

MAGIC = b"ECOMCHK\x00\x01"
CHUNK = 65536


def regular(path: Path) -> None:
    absolute = path.absolute()
    if any(p.is_symlink() or p.is_junction() for p in (absolute, *absolute.parents)):
        raise CheckpointError("CHECKPOINT_UNSAFE_PATH")
    if not absolute.is_file():
        raise CheckpointError("CHECKPOINT_UNSAFE_PATH")


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def unpublished(destination: Path) -> Iterator[BinaryIO]:
    if destination.exists() or destination.is_symlink():
        raise CheckpointError("CHECKPOINT_TARGET_EXISTS")
    parent = destination.parent.absolute()
    if not parent.is_dir() or any(
        p.is_symlink() or p.is_junction() for p in (parent, *parent.parents)
    ):
        raise CheckpointError("CHECKPOINT_UNSAFE_PATH")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=parent, prefix=".checkpoint-", delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            yield cast(BinaryIO, stream)
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic, and unlike rename/replace cannot overwrite an existing operator file.
        os.link(temporary, destination)
        sync_directory(parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _validate(key: bytes, maximum: int) -> None:
    if (
        type(key) is not bytes
        or len(key) != 32
        or type(maximum) is not int
        or not 1 <= maximum <= MAX_BYTES
    ):
        raise CheckpointError("CHECKPOINT_CONFIGURATION")


def seal(source: Path, destination: Path, key: bytes, *, max_bytes: int = MAX_BYTES) -> None:
    try:
        _validate(key, max_bytes)
        regular(source)
        if source.stat().st_size > max_bytes:
            raise CheckpointError("CHECKPOINT_CAPACITY")
        nonce = os.urandom(12)
        header = MAGIC + nonce
        encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
        encryptor.authenticate_additional_data(header)
        with source.open("rb") as incoming, unpublished(destination) as outgoing:
            outgoing.write(header)
            total = 0
            while chunk := incoming.read(CHUNK):
                total += len(chunk)
                if total > max_bytes:
                    raise CheckpointError("CHECKPOINT_CAPACITY")
                outgoing.write(encryptor.update(chunk))
            outgoing.write(encryptor.finalize())
            outgoing.write(encryptor.tag)
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError() from None


def unseal(source: Path, destination: Path, key: bytes, *, max_bytes: int = MAX_BYTES) -> None:
    try:
        _validate(key, max_bytes)
        regular(source)
        size = source.stat().st_size
        remaining = size - len(MAGIC) - 12 - 16
        if remaining < 0 or remaining > max_bytes:
            raise CheckpointError("CHECKPOINT_CAPACITY")
        with source.open("rb") as incoming, unpublished(destination) as outgoing:
            header = incoming.read(len(MAGIC) + 12)
            if header[: len(MAGIC)] != MAGIC:
                raise CheckpointError()
            incoming.seek(-16, os.SEEK_END)
            tag = incoming.read(16)
            incoming.seek(len(header))
            decryptor = Cipher(algorithms.AES(key), modes.GCM(header[-12:], tag)).decryptor()
            decryptor.authenticate_additional_data(header)
            while remaining:
                chunk = incoming.read(min(CHUNK, remaining))
                if not chunk:
                    raise CheckpointError()
                remaining -= len(chunk)
                outgoing.write(decryptor.update(chunk))
            outgoing.write(decryptor.finalize())
            if incoming.read(16) != tag or incoming.read(1):
                raise CheckpointError()
    except CheckpointError:
        raise
    except Exception:
        raise CheckpointError() from None
