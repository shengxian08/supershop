"""Explicitly prune expired inactive Agent sessions; this script is not a scheduler."""

import argparse
import asyncio
from contextlib import suppress

from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument("--limit", type=int, default=1_000)
    arguments = parser.parse_args()
    if not 1 <= arguments.retention_days <= 3_650:
        parser.error("--retention-days must be between 1 and 3650")
    if not 1 <= arguments.limit <= 1_000:
        parser.error("--limit must be between 1 and 1000")
    return arguments


async def prune(*, retention_days: int, limit: int) -> int:
    settings = Settings()
    if settings.database_url is None:
        raise SystemExit("ECOMMERCE_AGENT_DATABASE_URL is required.")
    engine = build_async_engine(DatabaseOptions(
        url=settings.database_url.get_secret_value(),
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout_seconds=settings.database_pool_timeout_seconds,
        pool_recycle_seconds=settings.database_pool_recycle_seconds,
    ))
    try:
        store = PostgresSessionStore(
            build_session_factory(engine),
            run_timeout_seconds=settings.agent_run_timeout_seconds,
            transaction_timeout_seconds=settings.session_database_timeout_seconds,
        )
        return await store.prune_expired_sessions(
            retention_days=retention_days,
            limit=limit,
        )
    finally:
        await engine.dispose()


def main() -> None:
    arguments = parse_arguments()
    deleted = None
    with suppress(Exception):
        deleted = asyncio.run(prune(
            retention_days=arguments.retention_days,
            limit=arguments.limit,
        ))
    if deleted is None:
        raise SystemExit("Session retention failed; check configuration and database availability.")
    print(f"pruned_sessions={deleted}")


if __name__ == "__main__":
    main()
