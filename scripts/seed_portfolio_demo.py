"""Seed the isolated portfolio Demo database; never imports production configuration."""

import asyncio
import os
import sys

from sqlalchemy.engine import make_url

from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.media.configuration import private_image_directory
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.portfolio.quality import quality_profile_from_environment
from ecommerce_agent.portfolio.quality_seed import seed_quality_fixtures
from ecommerce_agent.portfolio.seed import SEED_FAILURE_MESSAGE, seed_portfolio_demo


async def seed() -> None:
    settings = Settings()
    quality_profile, _ = quality_profile_from_environment()
    if (
        settings.environment is not AppEnvironment.DEMO
        or os.environ.get("APP_ENV", "").strip().lower() != "portfolio-demo"
        or settings.database_url is None
        or settings.image_storage_dir is None
    ):
        raise RuntimeError
    url = settings.database_url.get_secret_value()
    if make_url(url).drivername != "postgresql+asyncpg":
        raise RuntimeError
    directory = private_image_directory(
        settings.image_storage_dir, (settings.demo_static_dir or "frontend/dist",)
    )
    blobs = FileBlobStore(directory)
    engine = build_async_engine(DatabaseOptions(url=url, pool_size=1, max_overflow=0))
    try:
        factory = build_session_factory(engine)
        images = ImageAssetService(
            PostgresImageAssetRepository(factory), blobs, PillowUploadNormalizer()
        )
        await seed_portfolio_demo(factory, image_service=images, blob_store=blobs)
        if quality_profile:
            await seed_quality_fixtures(factory)
    finally:
        await engine.dispose()


def main() -> None:
    try:
        asyncio.run(seed())
    except Exception:
        print(SEED_FAILURE_MESSAGE, file=sys.stderr)
        raise SystemExit(1) from None
    print("Portfolio Demo synthetic seed verified.")


if __name__ == "__main__":
    main()
