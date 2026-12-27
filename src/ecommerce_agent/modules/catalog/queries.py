from dataclasses import dataclass
from uuid import UUID

from ecommerce_agent.execution.trace import traced
from ecommerce_agent.modules.catalog.errors import ProductNotFoundError
from ecommerce_agent.modules.catalog.models import ProductDetailView, ProductSearchView
from ecommerce_agent.modules.catalog.ports import CatalogQueryRepository
from ecommerce_agent.security.actor import ActorContext


@dataclass(frozen=True, slots=True)
class SearchProductsQuery:
    query: str
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class GetProductDetailQuery:
    product_id: UUID


class CatalogQueryService:
    def __init__(self, repository: CatalogQueryRepository) -> None:
        self._repository = repository

    @traced("business", "商品目录搜索服务")
    async def search_products(
        self,
        *,
        actor: ActorContext,
        query: SearchProductsQuery,
    ) -> ProductSearchView:
        return await self._repository.search_products(
            actor.tenant_id,
            query.query,
            query.limit,
            query.offset,
        )

    @traced("business", "读取当前商品详情")
    async def get_product_detail(
        self,
        *,
        actor: ActorContext,
        query: GetProductDetailQuery,
    ) -> ProductDetailView:
        result = await self._repository.get_product_detail(
            actor.tenant_id,
            query.product_id,
        )
        if result is None:
            raise ProductNotFoundError(query.product_id)
        return result
