"""Canonicalize uploaded rasters only; generated provenance bytes use a separate path."""

import io

from PIL import Image, ImageOps

from ecommerce_agent.infrastructure.media.concurrency import BoundedBlockingWork
from ecommerce_agent.infrastructure.models.openai_images import inspect_raster_image
from ecommerce_agent.media.assets import AssetError, NormalizedUpload
from ecommerce_agent.media.contracts import RasterImage

_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


class _BoundedOutput(io.BytesIO):
    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def write(self, buffer: bytes | bytearray) -> int:  # type: ignore[override]
        if self.tell() + len(buffer) > self.limit:
            raise ValueError("Image output exceeds limit.")
        return super().write(buffer)


class PillowUploadNormalizer:
    def __init__(self, *, max_pixels: int = 16_000_000, max_output_bytes: int = 16_777_216) -> None:
        self._max_pixels = max_pixels
        self._max_output_bytes = max_output_bytes
        self._work = BoundedBlockingWork(2)

    async def normalize(self, image: RasterImage) -> NormalizedUpload:
        return await self._work.run(self._normalize, image)

    def _normalize(self, image: RasterImage) -> NormalizedUpload:
        try:
            info = inspect_raster_image(image, max_bytes=10_485_760, max_pixels=self._max_pixels)
            with Image.open(io.BytesIO(image.data), formats=list(_FORMATS.values())) as original:
                oriented = ImageOps.exif_transpose(original)
                converted = oriented.convert("RGBA" if info.has_alpha else "RGB")
                # New pixels-only image: EXIF, comments and arbitrary upload metadata
                # are not copied into the image made available to other users/models.
                clean = Image.new(converted.mode, converted.size)
                clean.paste(converted)
                with _BoundedOutput(self._max_output_bytes) as output:
                    clean.save(output, format=_FORMATS[image.media_type])
                    data = output.getvalue()
                return NormalizedUpload(
                    RasterImage(data=data, media_type=image.media_type),
                    clean.width,
                    clean.height,
                )
        except (ValueError, OSError, SyntaxError, KeyError, Image.DecompressionBombError):
            pass
        raise AssetError("INVALID_IMAGE")
