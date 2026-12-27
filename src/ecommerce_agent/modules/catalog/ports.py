from typing import Protocol
from uuid import UUID

from ecommerce_agent.modules.catalog.management import (
    CatalogAccessView,
    CatalogAuditPage,
    CatalogCommand,
    CatalogCursor,
    CatalogMutationResult,
    CatalogProductPage,
    CatalogProductView,
    CatalogRemovalResult,
    CatalogScope,
    ProductCategory,
)
from ecommerce_agent.modules.catalog.models import ProductDetailView, ProductSearchView
from ecommerce_agent.modules.catalog.storefront import (
    StorefrontCursor,
    StorefrontDetail,
    StorefrontPage,
)


class StorefrontRepository(Protocol):
    async def list_products(
        self,
        tenant_id: UUID,
        query: str,
        limit: int,
        cursor: StorefrontCursor | None,
        category: ProductCategory | None,
    ) -> StorefrontPage: ...

    async def get_product(self, tenant_id: UUID, product_id: UUID) -> StorefrontDetail | None: ...


class CatalogManagementRepository(Protocol):
    async def get_access(self, scope: CatalogScope) -> CatalogAccessView: ...

    async def remove_product(
        self, scope: CatalogScope, product_id: UUID, expected_version: int,
        client_request_id: UUID, trace_id: UUID,
    ) -> CatalogRemovalResult: ...

    async def execute(
        self, scope: CatalogScope, command: CatalogCommand
    ) -> CatalogMutationResult: ...

    async def list_products(
        self,
        scope: CatalogScope,
        limit: int,
        cursor: CatalogCursor | None,
    ) -> CatalogProductPage: ...

    async def get_product(self, scope: CatalogScope, product_id: UUID) -> CatalogProductView: ...

    async def list_audit(
        self,
        scope: CatalogScope,
        product_id: UUID,
        limit: int,
        cursor: CatalogCursor | None,
    ) -> CatalogAuditPage: ...


class CatalogQueryRepository(Protocol):
    async def search_products(
        self,
        tenant_id: UUID,
        query: str,
        limit: int,
        offset: int,
    ) -> ProductSearchView:
        """Return an active catalog page scoped to one tenant."""
        ...

    async def get_product_detail(
        self,
        tenant_id: UUID,
        product_id: UUID,
    ) -> ProductDetailView | None:
        """Return one active product scoped to one tenant."""
        ...
