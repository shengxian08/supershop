"""Operator CLI; credentials/key from environment, no .env loading or provider actions."""

import argparse
import asyncio
import base64
import json
import os
import tempfile
from pathlib import Path
from uuid import UUID

from ecommerce_agent.operations.checkpoints.archive import regular, unseal
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError, RecoveryStatus
from ecommerce_agent.operations.checkpoints.package import unpack
from ecommerce_agent.operations.checkpoints.postgres import PgTools
from ecommerce_agent.operations.checkpoints.service import (
    backup,
    private_workspace,
    release,
    restore,
    status,
)


def key_from_environment() -> bytes:
    try:
        key = base64.b64decode(os.environ["ECOMMERCE_CHECKPOINT_KEY"], validate=True)
        if len(key) != 32:
            raise ValueError
        return key
    except Exception:
        raise CheckpointError("CHECKPOINT_KEY_REQUIRED") from None


def database_from_environment() -> str:
    value = os.environ.get("ECOMMERCE_AGENT_DATABASE_URL")
    if not value:
        raise CheckpointError("CHECKPOINT_DATABASE_REQUIRED")
    return value


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description=(
            "Encrypted maintenance checkpoint and guarded recovery. Run from the application root."
        )
    )
    commands = result.add_subparsers(dest="command", required=True)
    create = commands.add_parser("backup")
    create.add_argument("--storage", type=Path, required=True)
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--maintenance", action="store_true", required=True)
    create.add_argument("--pg-bin", type=Path)
    verify = commands.add_parser("verify")
    verify.add_argument("--input", type=Path, required=True)
    verify.add_argument("--workdir", type=Path, required=True)
    recover = commands.add_parser("restore")
    recover.add_argument("--input", type=Path, required=True)
    recover.add_argument("--storage", type=Path, required=True)
    recover.add_argument("--pg-bin", type=Path)
    commands.add_parser("status")
    approve = commands.add_parser("release")
    approve.add_argument("--storage", type=Path, required=True)
    approve.add_argument("--checkpoint-id", type=UUID, required=True)
    approve.add_argument("--review-note-file", type=Path, required=True)
    return result


async def execute(
    args: argparse.Namespace,
    *,
    database_url: str | None = None,
    key: bytes | None = None,
) -> dict[str, object]:
    if args.command == "verify":
        root = private_workspace(args.workdir)
        with tempfile.TemporaryDirectory(prefix=".verify-", dir=root) as directory:
            temporary = Path(directory)
            await owned_thread(
                unseal,
                args.input,
                temporary / "archive.tar",
                key if key is not None else key_from_environment(),
            )
            manifest = await owned_thread(unpack, temporary / "archive.tar", temporary / "content")
        return {
            "checkpoint_id": str(manifest.checkpoint_id),
            "schema_revision": manifest.schema_revision,
            "files": len(manifest.files),
            "verified": True,
        }
    url = database_url if database_url is not None else database_from_environment()
    if args.command == "backup":
        snapshot = await backup(
            url,
            args.storage,
            args.output,
            key if key is not None else key_from_environment(),
            tools=PgTools(url, args.pg_bin),
            maintenance=args.maintenance,
        )
        return {
            "checkpoint_id": str(snapshot.checkpoint_id),
            "schema_revision": snapshot.schema_revision,
            "files": len(snapshot.files),
            "encrypted": True,
        }
    current: RecoveryStatus | None
    if args.command == "restore":
        current = await restore(
            url,
            args.input,
            args.storage,
            key if key is not None else key_from_environment(),
            tools=PgTools(url, args.pg_bin),
        )
    elif args.command == "release":
        regular(args.review_note_file)
        if args.review_note_file.stat().st_size > 8000:
            raise CheckpointError("CHECKPOINT_REVIEW_REQUIRED")
        note = args.review_note_file.read_text(encoding="utf-8")
        current = await release(url, args.storage, args.checkpoint_id, note)
    else:
        current = await status(url)
    if current is None:
        return {"state": "normal", "recovery_required": False}
    return {
        "checkpoint_id": str(current.checkpoint_id),
        "state": current.state,
        "recovery_required": current.state != "released",
        "quarantined": current.quarantined,
    }


def main() -> None:
    args = parser().parse_args()
    try:
        result = asyncio.run(execute(args))
    except KeyboardInterrupt:
        print(json.dumps({"error": "CHECKPOINT_INTERRUPTED"}))
        raise SystemExit(130) from None
    except CheckpointError as error:
        print(json.dumps({"error": error.code}))
        raise SystemExit(1) from None
    except Exception:
        print(json.dumps({"error": "CHECKPOINT_OPERATION_FAILED"}))
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
