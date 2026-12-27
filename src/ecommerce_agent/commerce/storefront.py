"""Customer catalog operations derive the tenant exclusively from verified identity."""

from uuid import UUID

from ecommerce_agent.modules.catalog.management import (
    CatalogManagementError,
    parse_product_category,
    validate_catalog_page,
)
from ecommerce_agent.modules.catalog.ports import StorefrontRepository
from ecommerce_agent.modules.catalog.storefront import (
    StorefrontDetail,
    StorefrontPage,
    decode_storefront_cursor,
    normalize_search,
)
from ecommerce_agent.security.actor import ActorContext


class StorefrontService:
    def __init__(self, repository: StorefrontRepository) -> None:
        self._repository = repository

    async def list_products(
        self, *, actor: ActorContext, query: str = "", limit: int = 20,
        cursor: str | None = None,
        category: str | None = None,
    ) -> StorefrontPage:
        validate_catalog_page(limit)
        query = normalize_search(query)
        try:
            validated_category = parse_product_category(category) if category is not None else None
        except ValueError:
            raise CatalogManagementError("INVALID_CATALOG_INPUT") from None
        position = decode_storefront_cursor(actor.tenant_id, query, cursor, validated_category)
        return await self._repository.list_products(
            actor.tenant_id, query, limit, position, validated_category,
        )

    async def get_product(self, *, actor: ActorContext, product_id: UUID) -> StorefrontDetail:
        if not isinstance(product_id, UUID):
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        product = await self._repository.get_product(actor.tenant_id, product_id)
        if product is None:
            raise CatalogManagementError("PRODUCT_NOT_FOUND")
        return product
