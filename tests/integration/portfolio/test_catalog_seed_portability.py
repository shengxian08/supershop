"""The Demo source and both known upload encodings stay pinned."""

from hashlib import sha256
from pathlib import Path

import pytest

from ecommerce_agent.portfolio.catalog_seed import (
    PRODUCTS,
    verified_image,
    verified_png_bytes,
)


def test_headphone_manifest_accepts_only_recorded_normalized_encodings() -> None:
    product = PRODUCTS[0]
    assert product.matches_normalized(
        "ac279f40c533a14e950efead8ba2dc0938cc2014c5dfd2be0e811d7ffc7f5474",
        1_857_008,
    )
    assert product.matches_normalized(
        "837dcf00de9006b6c0ea598092b033cacbfc542c222e2669b0c28394db19609e",
        1_852_177,
    )
    assert not product.matches_normalized("0" * 64, 1_852_177)
    assert not product.matches_normalized(
        "837dcf00de9006b6c0ea598092b033cacbfc542c222e2669b0c28394db19609e",
        1_857_008,
    )


@pytest.mark.asyncio
async def test_source_png_metadata_tamper_is_rejected_even_if_pixels_are_unchanged(
    tmp_path: Path,
) -> None:
    product = PRODUCTS[0]
    raw = product.image_path.read_bytes()
    assert sha256(raw).hexdigest() == product.image_sha256
    (tmp_path / product.image_file).write_bytes(raw + b"untrusted trailing metadata")
    with pytest.raises(ValueError, match="Demo image verification failed"):
        await verified_image(product, directory=tmp_path)


@pytest.mark.asyncio
async def test_all_catalog_images_match_checked_in_source_and_platform_encoding() -> None:
    for product in PRODUCTS:
        if not product.has_image:
            continue
        for digest, size in product.known_png_variants():
            encoded = verified_png_bytes(product, digest, size)
            assert encoded.media_type == product.image_media_type
            assert sha256(encoded.data).hexdigest() == digest
            assert len(encoded.data) == size
        normalized = await verified_image(product)
        assert product.matches_normalized(
            sha256(normalized.image.data).hexdigest(), len(normalized.image.data)
        )
        assert normalized.image.media_type == product.image_media_type
        assert (normalized.width, normalized.height) == (
            product.image_width,
            product.image_height,
        )
