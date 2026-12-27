"""Cross-process advisory byte/file locks; lock files are never unlinked."""

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def blob_lock(path: Path) -> Iterator[None]:
    if path.is_symlink():
        raise OSError("Invalid lock file.")
    with path.open("a+b") as file:
        started = time.monotonic()
        while True:
            file.seek(0)
            try:
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() - started >= 2:
                    raise
                time.sleep(0.01)
        try:
            # Windows can lock byte 0 beyond EOF; initialize only as its owner.
            if os.fstat(file.fileno()).st_size == 0:
                file.write(b"0")
                file.flush()
            yield
        finally:
            file.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_UN)
