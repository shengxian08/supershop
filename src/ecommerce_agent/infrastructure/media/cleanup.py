"""Operator task: an interrupted batch can safely be run again."""

from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.media.assets import BlobStore


async def cleanup_image_blobs(
    repository: PostgresImageAssetRepository,
    blobs: BlobStore,
    *,
    limit: int = 50,
) -> int:
    completed = 0
    for key in await repository.cleanup_candidates(limit=limit):
        await blobs.retire(key)
        await repository.mark_retired(key)
        completed += 1
    return completed
