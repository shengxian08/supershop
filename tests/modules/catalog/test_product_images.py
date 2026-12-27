import hashlib
import json
from uuid import uuid4

import pytest

from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import _fingerprint
from ecommerce_agent.modules.catalog.management import (
    CatalogCommand,
    CatalogManagementError,
    ProductContent,
    ProductImageReference,
)


def test_old_catalog_request_fingerprint_is_unchanged_when_images_omitted() -> None:
    content = ProductContent("商品", "描述", 100, "CNY")
    command = CatalogCommand("create", uuid4(), uuid4(), sku="OLD", content=content)
    old = {
        "operation": "create",
        "product_id": None,
        "expected_version": None,
        "sku": "OLD",
        "content": {"name": "商品", "description": "描述", "price_minor": 100, "currency": "CNY"},
    }
    digest = hashlib.sha256(
        json.dumps(old, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    assert _fingerprint(command) == digest
    assert (
        _fingerprint(
            CatalogCommand(
                "create",
                command.client_request_id,
                uuid4(),
                sku="OLD",
                content=ProductContent("商品", "描述", 100, "CNY", ()),
            )
        )
        != digest
    )


def test_catalog_request_fingerprint_preserves_image_era_requests_without_category() -> None:
    image = ProductImageReference(uuid4(), "正面")
    content = ProductContent("商品", "描述", 100, "CNY", (image,))
    command = CatalogCommand("create", uuid4(), uuid4(), sku="OLD", content=content)
    old = {
        "operation": "create",
        "product_id": None,
        "expected_version": None,
        "sku": "OLD",
        "content": {
            "name": "商品",
            "description": "描述",
            "price_minor": 100,
            "currency": "CNY",
            "images": [{"asset_id": str(image.asset_id), "alt": image.alt}],
        },
    }
    digest = hashlib.sha256(
        json.dumps(old, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    assert _fingerprint(command) == digest
    assert _fingerprint(
        CatalogCommand(
            "create",
            command.client_request_id,
            uuid4(),
            sku="OLD",
            content=ProductContent("商品", "描述", 100, "CNY", (image,), category="home"),
        )
    ) != digest


def test_product_images_reject_duplicate_ids_overflow_and_control_characters() -> None:
    image = ProductImageReference(uuid4(), "正面")
    for images in ((image, image), tuple(ProductImageReference(uuid4(), "图") for _ in range(9))):
        with pytest.raises(CatalogManagementError):
            ProductContent("商品", "描述", 100, "CNY", images)
    with pytest.raises(CatalogManagementError):
        ProductImageReference(uuid4(), "bad\x00text")
