from collections.abc import Mapping
from uuid import UUID

import pytest

from ecommerce_agent.modules.catalog.models import (
    ProductDetailView,
    ProductSearchItemView,
    ProductSearchView,
)
from ecommerce_agent.modules.catalog.queries import CatalogQueryService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_product_detail import GetProductDetailTool
from ecommerce_agent.tools.adapters.search_products import SearchProductsTool
from ecommerce_agent.tools.contracts import JsonValue, ToolContext
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError

TENANT = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER = UUID("00000000-0000-0000-0000-000000000101")
PRODUCT = UUID("40000000-0000-0000-0000-000000000001")


class RecordingCatalogRepository:
    def __init__(self) -> None:
        self.search_calls: list[tuple[UUID, str, int, int]] = []
        self.detail_calls: list[tuple[UUID, UUID]] = []
        self.product_exists = True

    async def search_products(
        self, tenant_id: UUID, query: str, limit: int, offset: int
    ) -> ProductSearchView:
        self.search_calls.append((tenant_id, query, limit, offset))
        return ProductSearchView(
            items=(
                ProductSearchItemView(
                    product_id=PRODUCT,
                    sku="HEADPHONE-01",
                    name="Headphones",
                    price_minor=12_900,
                    currency="CNY",
                ),
            ),
            has_more=True,
            next_offset=5,
        )

    async def get_product_detail(
        self, tenant_id: UUID, product_id: UUID
    ) -> ProductDetailView | None:
        self.detail_calls.append((tenant_id, product_id))
        if not self.product_exists:
            return None
        return ProductDetailView(
            product_id=PRODUCT,
            sku="HEADPHONE-01",
            name="Headphones",
            description="Current catalog description",
            price_minor=12_900,
            currency="CNY",
        )


def context() -> ToolContext:
    return ToolContext(actor=ActorContext(TENANT, CUSTOMER))


@pytest.mark.asyncio
async def test_search_schema_is_strict_and_output_hides_identity_fields() -> None:
    repository = RecordingCatalogRepository()
    tool = SearchProductsTool(CatalogQueryService(repository))

    required = tool.definition.input_schema["required"]
    assert isinstance(required, tuple)
    assert required == ("query", "limit", "offset")
    assert tool.definition.input_schema["additionalProperties"] is False
    output = await tool.invoke(
        context=context(),
        arguments={"query": " headphone ", "limit": 5, "offset": 0},
    )

    assert repository.search_calls == [(TENANT, "headphone", 5, 0)]
    assert output.model_dump(mode="json") == {
        "items": [
            {
                "product_id": str(PRODUCT),
                "sku": "HEADPHONE-01",
                "name": "Headphones",
                "price_minor": 12_900,
                "currency": "CNY",
                "images": [],
            }
        ],
        "has_more": True,
        "next_offset": 5,
    }
    assert "tenant_id" not in output.model_dump()
    assert "is_active" not in output.model_dump()
    assert "description" not in output.model_dump()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    (
        {"query": "", "limit": 1, "offset": 0},
        {"query": "x" * 101, "limit": 1, "offset": 0},
        {"query": "x", "limit": 0, "offset": 0},
        {"query": "x", "limit": 21, "offset": 0},
        {"query": "x", "limit": True, "offset": 0},
        {"query": "x", "limit": 1, "offset": -1},
        {"query": "x", "limit": 1, "offset": 1_001},
        {"query": "x", "limit": 1, "offset": False},
        {"query": "x", "limit": 1, "offset": 0, "tenant_id": str(TENANT)},
    ),
)
async def test_search_rejects_invalid_or_untrusted_arguments(
    arguments: Mapping[str, JsonValue],
) -> None:
    tool = SearchProductsTool(CatalogQueryService(RecordingCatalogRepository()))

    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(context=context(), arguments=arguments)


@pytest.mark.asyncio
async def test_product_detail_serializes_uuid_and_safe_not_found() -> None:
    repository = RecordingCatalogRepository()
    tool = GetProductDetailTool(CatalogQueryService(repository))

    output = await tool.invoke(context=context(), arguments={"product_id": str(PRODUCT)})

    assert output.model_dump(mode="json") == {
        "product_id": str(PRODUCT),
        "sku": "HEADPHONE-01",
        "name": "Headphones",
        "description": "Current catalog description",
        "price_minor": 12_900,
        "currency": "CNY",
        "specifications": {
            "product_type": None,
            "wearing_style": None,
            "weight_g": None,
            "battery_hours": None,
            "noise_cancelling": None,
            "material": None,
            "dimensions": None,
            "use_cases": [],
            "source": None,
        },
        "available": None,
        "observed_at": None,
        "images": [],
    }
    assert repository.detail_calls == [(TENANT, PRODUCT)]
    repository.product_exists = False
    with pytest.raises(ToolRejectedError) as captured:
        await tool.invoke(context=context(), arguments={"product_id": str(PRODUCT)})
    assert captured.value.code == "PRODUCT_NOT_FOUND"
    assert captured.value.message == "Product was not found."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    (
        {},
        {"product_id": "not-a-uuid"},
        {"product_id": str(PRODUCT), "tenant_id": str(TENANT)},
    ),
)
async def test_product_detail_rejects_invalid_or_untrusted_arguments(
    arguments: Mapping[str, JsonValue],
) -> None:
    tool = GetProductDetailTool(CatalogQueryService(RecordingCatalogRepository()))

    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(context=context(), arguments=arguments)
