"""Bounded administrative commands using only explicitly mounted secret files."""

import argparse
import asyncio
import base64
import json
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.media.cleanup import cleanup_image_blobs
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.operations.checkpoints import cli as checkpoint
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError
from ecommerce_agent.operations.deployment.configuration import (
    IMAGE_ROOT,
    SECRET_ROOT,
    DeploymentError,
    read_secret,
)
from ecommerce_agent.operations.deployment.migration import migrate


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="operation", required=True)
    commands.add_parser("migrate")
    commands.add_parser("checkpoint", parents=[checkpoint.parser()], add_help=False)
    access = commands.add_parser("access")
    access.add_argument("action", choices=("grant", "revoke"))
    access.add_argument("--tenant-id", type=UUID, required=True)
    access.add_argument("--customer-id", type=UUID, required=True)
    access.add_argument("--subject", required=True)
    access.add_argument("--role", choices=("catalog_editor", "catalog_manager"))
    access.add_argument("--reason", required=True)
    commands.add_parser("cleanup-images")
    return result


async def execute(args: argparse.Namespace, *, root: Path = SECRET_ROOT) -> dict[str, object]:
    if args.operation == "checkpoint":
        key = None
        if args.command in {"backup", "restore", "verify"}:
            key = base64.b64decode(
                read_secret(root / "commerce_checkpoint_key", maximum=128), validate=True
            )
            if len(key) != 32:
                raise DeploymentError()
        url = (
            ""
            if args.command == "verify"
            else read_secret(root / "commerce_admin_database", maximum=4096)
        )
        return await checkpoint.execute(args, database_url=url, key=key)
    url = read_secret(root / "commerce_admin_database", maximum=4096)
    if args.operation == "migrate":
        return await migrate(url, read_secret(root / "commerce_database", maximum=4096))
    engine = create_async_engine(url)
    try:
        await ensure_recovery_released(engine)
        factory = build_session_factory(engine)
        if args.operation == "access":
            if args.action == "grant" and args.role is None:
                raise DeploymentError()
            changed = await change_catalog_access(
                factory,
                tenant_id=args.tenant_id,
                customer_id=args.customer_id,
                actor_subject=args.subject,
                role=args.role,
                is_active=args.action == "grant",
                reason=args.reason,
            )
            return {"catalog_access_changed": changed}
        if args.operation == "cleanup-images":
            count = await cleanup_image_blobs(
                PostgresImageAssetRepository(factory),
                FileBlobStore(Path(IMAGE_ROOT)),
            )
            return {"image_blobs_retired": count}
        raise DeploymentError()
    finally:
        await engine.dispose()


def main() -> None:
    args = parser().parse_args()
    try:
        result = asyncio.run(execute(args))
    except KeyboardInterrupt:
        print(json.dumps({"error": "DEPLOYMENT_INTERRUPTED"}))
        raise SystemExit(130) from None
    except (DeploymentError, CheckpointError) as error:
        print(json.dumps({"error": error.code}))
        raise SystemExit(1) from None
    except Exception:
        print(json.dumps({"error": "DEPLOYMENT_OPERATION_FAILED"}))
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
