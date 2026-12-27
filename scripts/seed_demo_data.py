"""Seed exactly one explicit synthetic demo tenant; never runs during import/startup."""

import argparse
import asyncio
import os
import sys
from typing import Never
from uuid import UUID

from sqlalchemy.engine import make_url

from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.demo.fixtures import DEMO_TENANTS
from ecommerce_agent.demo.seed import SEED_FAILURE_MESSAGE, DemoSeedError, seed_demo_tenant
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)


class _SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise DemoSeedError()


async def seed(tenant_id: UUID) -> None:
    if (
        tenant_id not in DEMO_TENANTS
        or os.environ.get("APP_ENV", "").strip().lower() == "production"
    ):
        raise DemoSeedError()
    settings = Settings()
    if settings.environment is AppEnvironment.PRODUCTION or settings.database_url is None:
        raise DemoSeedError()
    url = settings.database_url.get_secret_value()
    if make_url(url).drivername != "postgresql+asyncpg":
        raise DemoSeedError()
    engine = build_async_engine(
        DatabaseOptions(
            url=url,
            pool_size=1,
            max_overflow=0,
            pool_timeout_seconds=settings.database_pool_timeout_seconds,
            pool_recycle_seconds=settings.database_pool_recycle_seconds,
        )
    )
    try:
        await seed_demo_tenant(
            build_session_factory(engine),
            tenant_id,
            timeout_seconds=settings.session_database_timeout_seconds,
        )
    finally:
        await engine.dispose()


def main() -> None:
    failed = False
    try:
        parser = _SafeParser(description=__doc__)
        parser.add_argument("--tenant-id", required=True)
        arguments = parser.parse_args()
        tenant_id = UUID(arguments.tenant_id)
        asyncio.run(seed(tenant_id))
    except Exception:
        failed = True
    if failed:
        print(SEED_FAILURE_MESSAGE, file=sys.stderr)
        raise SystemExit(1)
    print("Demo tenant seed verified.")


if __name__ == "__main__":
    main()
