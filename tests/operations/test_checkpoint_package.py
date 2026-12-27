import hashlib
import io
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.operations.checkpoints.contracts import (
    CheckpointError,
    CheckpointManifest,
    FileEntry,
)
from ecommerce_agent.operations.checkpoints.package import pack, unpack


def manifest(data: bytes = b"DATABASE") -> CheckpointManifest:
    return CheckpointManifest(
        checkpoint_id=uuid4(),
        created_at=datetime.now(UTC),
        schema_revision="20260913_0028",
        files=(
            FileEntry(
                path="database.dump", size=len(data), sha256=hashlib.sha256(data).hexdigest()
            ),
        ),
        table_counts={"orders": 1},
    )


@pytest.mark.parametrize("value", [True, 1.0, "1", 2])
def test_version_is_a_supported_integer(value: object) -> None:
    data = manifest().model_dump(mode="json")
    data["version"] = value
    with pytest.raises(ValidationError):
        CheckpointManifest.model_validate(data)


def test_pack_unpack_validated_manifest_and_exact_files(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "database.dump").write_bytes(b"DATABASE")
    snapshot = manifest()
    pack(source, snapshot, tmp_path / "bundle.tar")
    restored = unpack(tmp_path / "bundle.tar", tmp_path / "restored")
    assert restored == snapshot
    assert (tmp_path / "restored/database.dump").read_bytes() == b"DATABASE"
    with pytest.raises(CheckpointError):
        unpack(tmp_path / "bundle.tar", tmp_path / "restored")


@pytest.mark.parametrize(
    "attack", ["traversal", "symlink", "hardlink", "duplicate", "digest", "oversize", "pax"]
)
def test_unpack_rejects_unsafe_or_inconsistent_members(tmp_path: Path, attack: str) -> None:
    archive = tmp_path / "bad.tar"
    data = manifest().model_dump_json().encode()
    with tarfile.open(archive, "w", format=tarfile.USTAR_FORMAT) as tar:
        header = tarfile.TarInfo("manifest.json")
        header.size = len(data)
        tar.addfile(header, io.BytesIO(data))
        item = tarfile.TarInfo("../escape" if attack == "traversal" else "database.dump")
        item.size = 8
        if attack in {"symlink", "hardlink", "pax"}:
            item.type = {
                "symlink": tarfile.SYMTYPE,
                "hardlink": tarfile.LNKTYPE,
                "pax": tarfile.XHDTYPE,
            }[attack]
            item.linkname = "../escape"
        if attack == "oversize":
            item.size = 999999999999
        if attack == "oversize":
            tar.fileobj.write(item.tobuf())
        else:
            tar.addfile(item, io.BytesIO(b"WRONGDAT" if attack == "digest" else b"DATABASE"))
        if attack == "duplicate":
            tar.addfile(item, io.BytesIO(b"DATABASE"))
    with pytest.raises(CheckpointError):
        unpack(archive, tmp_path / "restored")
    assert not (tmp_path / "escape").exists()
