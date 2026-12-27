from uuid import UUID

import pytest

from ecommerce_agent.modules.catalog.errors import ProductNotFoundError
from ecommerce_agent.modules.catalog.models import (
    ProductDetailView,
    ProductSearchItemView,
    ProductSearchView,
)
from ecommerce_agent.modules.catalog.queries import (
    CatalogQueryService,
    GetProductDetailQuery,
    SearchProductsQuery,
)
from ecommerce_agent.security.actor import ActorContext

TENANT = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER = UUID("00000000-0000-0000-0000-000000000101")
PRODUCT = UUID("40000000-0000-0000-0000-000000000001")


class RecordingCatalogRepository:
    def __init__(self) -> None:
        self.search_calls: list[tuple[UUID, str, int, int]] = []
        self.detail_calls: list[tuple[UUID, UUID]] = []

    async def search_products(
        self,
        tenant_id: UUID,
        query: str,
        limit: int,
        offset: int,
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
            has_more=False,
            next_offset=None,
        )

    async def get_product_detail(
        self,
        tenant_id: UUID,
        product_id: UUID,
    ) -> ProductDetailView | None:
        self.detail_calls.append((tenant_id, product_id))
        return None


@pytest.mark.asyncio
async def test_search_passes_only_trusted_actor_tenant_to_repository() -> None:
    repository = RecordingCatalogRepository()
    service = CatalogQueryService(repository)

    result = await service.search_products(
        actor=ActorContext(TENANT, CUSTOMER),
        query=SearchProductsQuery(query="headphone", limit=5, offset=2),
    )

    assert repository.search_calls == [(TENANT, "headphone", 5, 2)]
    assert result.items[0].product_id == PRODUCT


@pytest.mark.asyncio
async def test_missing_product_becomes_safe_not_found() -> None:
    repository = RecordingCatalogRepository()
    service = CatalogQueryService(repository)

    with pytest.raises(ProductNotFoundError) as captured:
        await service.get_product_detail(
            actor=ActorContext(TENANT, CUSTOMER),
            query=GetProductDetailQuery(product_id=PRODUCT),
        )

    assert repository.detail_calls == [(TENANT, PRODUCT)]
    assert captured.value.code == "PRODUCT_NOT_FOUND"
    assert str(captured.value) == "Product was not found."
