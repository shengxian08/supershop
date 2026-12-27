import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ecommerce_agent.infrastructure.media.file_lock import blob_lock


def test_new_blob_lock_initializes_one_byte_and_can_be_reacquired(tmp_path: Path) -> None:
    path = tmp_path / "blob.lock"
    for _ in range(2):
        with blob_lock(path):
            assert path.stat().st_size == 1
    assert path.read_bytes() == b"0"


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows mandatory byte locks")
def test_empty_blob_lock_waits_for_byte_owner_before_initializing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import msvcrt

    path = tmp_path / "blob.lock"
    attempted, entered = threading.Event(), threading.Event()
    original = msvcrt.locking

    def observed_locking(fd: int, mode: int, count: int) -> None:
        try:
            original(fd, mode, count)
        except OSError:
            attempted.set()
            raise

    def contender() -> None:
        try:
            with blob_lock(path):
                entered.set()
        finally:
            # The old implementation fails in flush before attempting a lock.
            attempted.set()

    with path.open("a+b") as holder:
        # Windows permits locking beyond EOF. A contender must acquire byte 0
        # before writing the first byte, which otherwise raises EACCES.
        original(holder.fileno(), msvcrt.LK_NBLCK, 1)
        monkeypatch.setattr(msvcrt, "locking", observed_locking)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(contender)
            try:
                assert attempted.wait(1)
                assert not entered.is_set()
                assert os.fstat(holder.fileno()).st_size == 0
            finally:
                holder.seek(0)
                original(holder.fileno(), msvcrt.LK_UNLCK, 1)
            future.result(timeout=3)
    assert entered.is_set()
    assert path.read_bytes() == b"0"
