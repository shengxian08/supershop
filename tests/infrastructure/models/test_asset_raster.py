import io

import pytest
from PIL import Image

from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import RasterImage


def raster(format: str = "PNG", *, orientation: int | None = None) -> bytes:
    output = io.BytesIO()
    image = Image.new("RGB", (30, 20), "teal")
    exif = Image.Exif()
    exif[270] = "PRIVATE_DESCRIPTION"
    if orientation is not None:
        exif[274] = orientation
    image.save(output, format=format, exif=exif)
    return output.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "format,mime", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")]
)
async def test_upload_decodes_orients_and_removes_user_metadata(format: str, mime: str) -> None:
    normalizer = PillowUploadNormalizer()
    result = await normalizer.normalize(
        RasterImage.model_validate(
            {
                "data": raster(format, orientation=6),
                "media_type": mime,
            }
        )
    )
    assert (result.width, result.height) == (20, 30)
    with Image.open(io.BytesIO(result.image.data)) as checked:
        assert not checked.getexif()
        assert "PRIVATE_DESCRIPTION" not in str(checked.info)
        checked.load()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data,mime",
    [
        (b"<svg><script>alert(1)</script></svg>", "image/png"),
        (raster("JPEG"), "image/png"),
        (raster()[:50], "image/png"),
    ],
    ids=["svg", "mime-disguise", "truncated"],
)
async def test_upload_rejects_untrusted_raster(data: bytes, mime: str) -> None:
    with pytest.raises(AssetError) as caught:
        await PillowUploadNormalizer().normalize(
            RasterImage.model_validate(
                {
                    "data": data,
                    "media_type": mime,
                }
            )
        )
    assert caught.value.code == "INVALID_IMAGE"
    assert caught.value.__context__ is None


@pytest.mark.asyncio
async def test_pixel_output_and_animation_limits() -> None:
    with pytest.raises(AssetError):
        await PillowUploadNormalizer(max_pixels=100).normalize(
            RasterImage(data=raster(), media_type="image/png")
        )
    with pytest.raises(AssetError):
        await PillowUploadNormalizer(max_output_bytes=50).normalize(
            RasterImage(data=raster(), media_type="image/png")
        )
    data = io.BytesIO()
    Image.new("RGB", (2, 2)).save(
        data, format="PNG", save_all=True, append_images=[Image.new("RGB", (2, 2), "red")]
    )
    with pytest.raises(AssetError):
        await PillowUploadNormalizer().normalize(
            RasterImage(data=data.getvalue(), media_type="image/png")
        )
