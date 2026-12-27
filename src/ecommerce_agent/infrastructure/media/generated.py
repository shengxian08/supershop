"""Validate generated images without rewriting provider provenance bytes."""

from ecommerce_agent.infrastructure.media.concurrency import BoundedBlockingWork
from ecommerce_agent.infrastructure.models.openai_images import inspect_raster_image
from ecommerce_agent.media.contracts import ImageResult
from ecommerce_agent.media.jobs import ImageJobInput


class GeneratedImageVerifier:
    def __init__(self) -> None:
        self._work = BoundedBlockingWork(2)

    async def verify(self, result: ImageResult, request: ImageJobInput) -> None:
        info = await self._work.run(
            inspect_raster_image, result.image, max_bytes=16_777_216, max_pixels=16_000_000
        )
        dimensions = tuple(int(value) for value in request.size.split("x"))
        media = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}[
            request.output_format
        ]
        if (
            (info.width, info.height) != (result.width, result.height)
            or (info.width, info.height) != dimensions
            or result.image.media_type != media
        ):
            raise ValueError("Invalid generated image metadata.")
