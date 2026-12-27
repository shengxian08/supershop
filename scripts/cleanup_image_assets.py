"""Retire one bounded batch of failed/expired private uploads; no user-facing endpoint."""

import asyncio

from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.media.cleanup import cleanup_image_blobs
from ecommerce_agent.infrastructure.media.configuration import private_image_directory
from ecommerce_agent.infrastructure.media.files import FileBlobStore


async def cleanup() -> int:
    settings = Settings()
    if settings.database_url is None or settings.image_storage_dir is None:
        raise ValueError("Database and private image storage are required.")
    directory = private_image_directory(
        settings.image_storage_dir,
        tuple(
            value
            for value in (settings.web_static_dir, settings.demo_static_dir)
            if value is not None
        ),
    )
    engine = build_async_engine(DatabaseOptions(url=settings.database_url.get_secret_value()))
    try:
        return await cleanup_image_blobs(
            PostgresImageAssetRepository(build_session_factory(engine)),
            FileBlobStore(directory),
        )
    finally:
        await engine.dispose()


def main() -> None:
    try:
        count = asyncio.run(cleanup())
    except Exception:
        raise SystemExit(
            "Image cleanup failed; check private storage and database configuration."
        ) from None
    print(f"image_blobs_retired={count}")


if __name__ == "__main__":
    main()
