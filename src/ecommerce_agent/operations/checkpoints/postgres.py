"""Bounded native PostgreSQL16 client invocation. No shell, DSN arguments or raw stderr."""

import os
import re
import subprocess
import threading
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

from sqlalchemy.engine import make_url

from ecommerce_agent.operations.checkpoints.archive import CHUNK, regular, unpublished
from ecommerce_agent.operations.checkpoints.contracts import GUARD_TABLE, MAX_BYTES, CheckpointError


class PgTools:
    def __init__(
        self, database_url: str, bin_directory: Path | None = None, timeout: int = 900
    ) -> None:
        try:
            url = make_url(database_url)
            if (
                url.drivername != "postgresql+asyncpg"
                or not url.host
                or not url.database
                or not url.username
                or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}", url.database)
            ):
                raise ValueError
            if type(timeout) is not int or not 1 <= timeout <= 3600:
                raise ValueError
            environment = {
                key: value
                for key, value in os.environ.items()
                if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "LANG"}
            }
            environment.update(
                PGHOST=url.host,
                PGPORT=str(url.port or 5432),
                PGDATABASE=url.database,
                PGUSER=url.username,
                PGAPPNAME="ecommerce-checkpoint",
                PGCONNECT_TIMEOUT="10",
            )
            if url.password is not None:
                environment["PGPASSWORD"] = url.password
            for name, value in url.query.items():
                mapped = {
                    "ssl": "PGSSLMODE",
                    "sslmode": "PGSSLMODE",
                    "sslrootcert": "PGSSLROOTCERT",
                    "sslcert": "PGSSLCERT",
                    "sslkey": "PGSSLKEY",
                }.get(name)
                if mapped is None or not isinstance(value, str):
                    raise ValueError
                environment[mapped] = value
            self._environment, self._bin, self._timeout = environment, bin_directory, timeout
        except Exception:
            raise CheckpointError("CHECKPOINT_CONFIGURATION") from None

    def _argv(self, name: str, arguments: list[str]) -> list[str]:
        program = str(self._bin / name) if self._bin else name
        return [program, *arguments]

    def check(self) -> None:
        try:
            for name in ("pg_dump", "pg_restore"):
                result = subprocess.run(
                    self._argv(name, ["--version"]),
                    env=self._environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
                if (
                    result.returncode
                    or len(result.stdout) > 512
                    or not re.search(rb"PostgreSQL\) 16\.", result.stdout)
                ):
                    raise ValueError
        except Exception:
            raise CheckpointError("CHECKPOINT_POSTGRES_CLIENT") from None

    def _execute(
        self, name: str, arguments: list[str], incoming: BinaryIO | int, outgoing: BinaryIO | int
    ) -> None:
        try:
            result = subprocess.run(
                self._argv(name, arguments),
                env=self._environment,
                stdin=incoming,
                stdout=outgoing,
                stderr=subprocess.DEVNULL,
                timeout=self._timeout,
                check=False,
            )
            if result.returncode:
                raise ValueError
        except Exception:
            raise CheckpointError("CHECKPOINT_DATABASE_COMMAND") from None

    def dump(self, destination: Path, snapshot: str) -> None:
        if not re.fullmatch(r"[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+", snapshot):
            raise CheckpointError()
        with unpublished(destination) as file:
            self._dump(
                [
                    "--format=custom",
                    "--no-owner",
                    "--no-privileges",
                    "--lock-wait-timeout=5000",
                    f"--exclude-table=public.{GUARD_TABLE}",
                    f"--snapshot={snapshot}",
                ],
                file,
            )
            file.flush()
            file.seek(0)
            if file.read(5) != b"PGDMP":
                raise CheckpointError("CHECKPOINT_DATABASE_COMMAND")

    def _dump(self, arguments: list[str], output: BinaryIO) -> None:
        process: subprocess.Popen[bytes] | None = None
        timer: threading.Timer | None = None
        expired = threading.Event()
        try:
            process = subprocess.Popen(
                self._argv("pg_dump", arguments),
                env=self._environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            child = process

            def timeout() -> None:
                expired.set()
                with suppress(OSError):
                    child.kill()

            timer = threading.Timer(self._timeout, timeout)
            timer.start()
            if process.stdout is None:
                raise CheckpointError("CHECKPOINT_DATABASE_COMMAND")
            count = 0
            while chunk := process.stdout.read(CHUNK):
                count += len(chunk)
                if count > MAX_BYTES:
                    raise CheckpointError("CHECKPOINT_CAPACITY")
                output.write(chunk)
            if process.wait(timeout=self._timeout) or expired.is_set():
                raise CheckpointError("CHECKPOINT_DATABASE_COMMAND")
        except CheckpointError:
            raise
        except Exception:
            raise CheckpointError("CHECKPOINT_DATABASE_COMMAND") from None
        finally:
            if timer is not None:
                timer.cancel()
                timer.join()
            if process is not None:
                with suppress(OSError):
                    process.kill()
                process.wait()
                if process.stdout is not None:
                    process.stdout.close()

    def restore(self, source: Path) -> None:
        regular(source)
        with source.open("rb", buffering=0) as file:
            if file.read(5) != b"PGDMP":
                raise CheckpointError()
            file.seek(0)
            self._execute(
                "pg_restore",
                [
                    "--dbname=" + self._environment["PGDATABASE"],
                    "--single-transaction",
                    "--exit-on-error",
                    "--no-owner",
                    "--no-privileges",
                ],
                file,
                subprocess.DEVNULL,
            )
