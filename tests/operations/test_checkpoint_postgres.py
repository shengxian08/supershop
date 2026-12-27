import io
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.operations.checkpoints.contracts import CheckpointError
from ecommerce_agent.operations.checkpoints.postgres import PgTools


def test_pg_tools_keep_credentials_out_of_arguments_and_suppress_raw_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[list[str], dict[str, Any]]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append((argv, kwargs))
        if "--version" in argv:
            return subprocess.CompletedProcess(argv, 0, b"pg_dump (PostgreSQL) 16.10", b"")
        kwargs["stdout"].write(b"PGDMParchive")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)

    def popen(argv: list[str], **kwargs: Any) -> Any:
        seen.append((argv, kwargs))
        return DumpProcess(b"PGDMParchive")

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setenv("ECOMMERCE_CHECKPOINT_KEY", "must-not-inherit")
    tools = PgTools("postgresql+asyncpg://user:PRIVATE_PASSWORD@localhost:5432/shop")
    tools.check()
    tools.dump(tmp_path / "dump", "00000001-00000002-1")
    assert all("PRIVATE_PASSWORD" not in str(argv) for argv, _ in seen)
    assert seen[-1][1]["env"]["PGPASSWORD"] == "PRIVATE_PASSWORD"
    assert seen[-1][1]["stderr"] is subprocess.DEVNULL
    assert "ECOMMERCE_CHECKPOINT_KEY" not in seen[-1][1]["env"]
    assert "--snapshot=00000001-00000002-1" in seen[-1][0]

    def failed(argv: list[str], **kwargs: Any) -> None:
        raise OSError("PRIVATE_PROVIDER_ERROR")

    monkeypatch.setattr(subprocess, "run", failed)
    with pytest.raises(CheckpointError) as error:
        tools.restore(tmp_path / "dump")
    assert "PRIVATE" not in str(error.value)


def test_restore_child_receives_archive_from_byte_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os

    archive = tmp_path / "dump"
    archive.write_bytes(b"PGDMP" + b"x" * 10000)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert os.read(kwargs["stdin"].fileno(), 5) == b"PGDMP"
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    PgTools("postgresql+asyncpg://u:p@localhost/db").restore(archive)


class DumpProcess:
    def __init__(self, data: bytes) -> None:
        self.stdout = io.BytesIO(data)
        self.killed = False

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return -1 if self.killed else 0


def test_oversized_dump_is_killed_and_never_published(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import ecommerce_agent.operations.checkpoints.postgres as module

    process = DumpProcess(b"PGDMP" + b"x" * 100)
    monkeypatch.setattr(module, "MAX_BYTES", 32)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(CheckpointError, match="CHECKPOINT_CAPACITY"):
        PgTools("postgresql+asyncpg://u:p@localhost/db").dump(tmp_path / "dump", "1-2-1")
    assert process.killed and not (tmp_path / "dump").exists()
    assert not list(tmp_path.glob(".checkpoint-*"))
