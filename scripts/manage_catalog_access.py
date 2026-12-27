"""Explicit database-operator grant/revoke for an existing customer and verified subject."""

import argparse
import asyncio
from uuid import UUID

from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("grant", "revoke"))
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--customer-id", type=UUID, required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--role", choices=("catalog_editor", "catalog_manager"))
    parser.add_argument("--reason", required=True)
    parsed = parser.parse_args()
    if parsed.action == "grant" and parsed.role is None:
        parser.error("grant requires --role")
    return parsed


async def change(parsed: argparse.Namespace) -> bool:
    settings = Settings()
    if settings.database_url is None:
        raise ValueError("Database configuration is required.")
    engine = build_async_engine(DatabaseOptions(
        url=settings.database_url.get_secret_value(),
        pool_size=settings.database_pool_size, max_overflow=settings.database_max_overflow,
        pool_timeout_seconds=settings.database_pool_timeout_seconds,
        pool_recycle_seconds=settings.database_pool_recycle_seconds,
    ))
    try:
        return await change_catalog_access(
            build_session_factory(engine), tenant_id=parsed.tenant_id,
            customer_id=parsed.customer_id, actor_subject=parsed.subject,
            role=parsed.role, is_active=parsed.action == "grant", reason=parsed.reason,
        )
    finally:
        await engine.dispose()


def main() -> None:
    parsed = arguments()
    try:
        changed = asyncio.run(change(parsed))
    except Exception:
        raise SystemExit(
            "Catalog access change failed; check configuration, identity and database."
        ) from None
    print("catalog_access=changed" if changed else "catalog_access=unchanged")


if __name__ == "__main__":
    main()
