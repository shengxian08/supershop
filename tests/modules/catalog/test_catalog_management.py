from datetime import UTC, datetime
from uuid import UUID

import pytest


def test_catalog_view_rejects_untrusted_orm_category_with_storage_error() -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow
    from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import _view
    from ecommerce_agent.modules.catalog.management import CatalogManagementError

    now = datetime.now(UTC)
    product = ProductRow(
        tenant_id=UUID(int=1), id=UUID(int=2), sku="INVALID-CATEGORY",
        name="Name", description="Description", price_minor=100, currency="CNY",
        category="invalid", is_active=False, version=1, published_revision=None,
        images=[], created_at=now, updated_at=now, archived_at=None,
    )
    with pytest.raises(CatalogManagementError) as caught:
        _view(product, None)
    assert caught.value.code == "CATALOG_STORAGE_UNAVAILABLE"


def test_product_content_trims_text_and_rejects_unsafe_values() -> None:
    from ecommerce_agent.modules.catalog.management import ProductContent

    content = ProductContent(" Name ", " Description ", 100, " CNY ")
    assert content.name == "Name"
    assert content.description == "Description"
    assert content.currency == "CNY"


@pytest.mark.parametrize("category", ["digital", "home", "daily", "other"])
def test_product_content_accepts_supported_category(category: str) -> None:
    from ecommerce_agent.modules.catalog.management import ProductContent, parse_product_category

    parsed = parse_product_category(category)
    assert parsed == category
    assert ProductContent("灯", "阅读灯", 18900, "CNY", category=parsed).category == category


@pytest.mark.parametrize("category", ["fashion", "", "Digital", 1])
def test_product_content_rejects_unsupported_category(category: object) -> None:
    from ecommerce_agent.modules.catalog.management import CatalogManagementError, ProductContent

    with pytest.raises(CatalogManagementError) as captured:
        ProductContent("灯", "阅读灯", 18900, "CNY", category=category)  # type: ignore[arg-type]
    assert captured.value.code == "INVALID_CATALOG_INPUT"


def test_product_content_omits_category_for_legacy_writes() -> None:
    from ecommerce_agent.modules.catalog.management import ProductContent

    assert ProductContent("灯", "阅读灯", 18900, "CNY").category is None


@pytest.mark.parametrize(
    "values",
    [
        (" ", "Description", 100, "CNY"),
        ("Name\x00", "Description", 100, "CNY"),
        ("Name", "Description\x00", 100, "CNY"),
        ("Name", "Description", True, "CNY"),
        ("Name", "Description", 1.5, "CNY"),
        ("Name", "Description", -1, "CNY"),
        ("Name", "Description", 9_000_000_000_001, "CNY"),
        ("Name", "Description", 100, "cny"),
    ],
)
def test_product_content_rejects_invalid_values(values: tuple[object, ...]) -> None:
    from ecommerce_agent.modules.catalog.management import (
        CatalogManagementError,
        ProductContent,
    )

    with pytest.raises(CatalogManagementError) as captured:
        ProductContent(*values)  # type: ignore[arg-type]
    assert captured.value.code == "INVALID_CATALOG_INPUT"
    assert str(captured.value) == "Catalog input is invalid."


def test_scope_requires_verified_subject() -> None:
    from ecommerce_agent.modules.catalog.management import CatalogManagementError, CatalogScope

    with pytest.raises(CatalogManagementError) as captured:
        CatalogScope(UUID(int=1), UUID(int=2), " ")
    assert captured.value.code == "FORBIDDEN"


def test_description_preserves_paragraphs_and_normalizes_line_endings() -> None:
    from ecommerce_agent.modules.catalog.management import ProductContent

    content = ProductContent("Name", "First\r\n\r\nSecond\tcolumn\rThird", 100, "CNY")
    assert content.description == "First\n\nSecond\tcolumn\nThird"


def test_cursor_is_scoped_to_tenant_and_query_kind() -> None:
    from datetime import UTC, datetime

    from ecommerce_agent.modules.catalog.management import (
        CatalogCursor,
        CatalogManagementError,
        CatalogScope,
        decode_catalog_cursor,
        encode_catalog_cursor,
    )

    scope = CatalogScope(UUID(int=1), UUID(int=2), "merchant")
    position = CatalogCursor(datetime.now(UTC), UUID(int=3))
    cursor = encode_catalog_cursor(scope, position)
    assert decode_catalog_cursor(scope, cursor) == position
    for other_scope, other_cursor, product_id in [
        (CatalogScope(UUID(int=4), UUID(int=2), "merchant"), cursor, None),
        (scope, cursor, UUID(int=5)),
        (scope, "bad cursor", None),
        (scope, "x" * 513, None),
        (scope, encode_catalog_cursor(scope, position, UUID(int=5)), UUID(int=6)),
    ]:
        with pytest.raises(CatalogManagementError) as captured:
            decode_catalog_cursor(other_scope, other_cursor, product_id)
        assert captured.value.code == "INVALID_CATALOG_INPUT"
        assert captured.value.__context__ is None
