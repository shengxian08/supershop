"""Trusted identity and validated business input enter catalog commands here."""

from uuid import UUID

from ecommerce_agent.modules.catalog.management import (
    CatalogAccessView,
    CatalogAuditPage,
    CatalogCommand,
    CatalogManagementError,
    CatalogMutationResult,
    CatalogOperation,
    CatalogProductPage,
    CatalogProductView,
    CatalogRemovalResult,
    CatalogScope,
    ProductCategory,
    ProductContent,
    ProductImageReference,
    decode_catalog_cursor,
    validate_catalog_page,
)
from ecommerce_agent.modules.catalog.ports import CatalogManagementRepository
from ecommerce_agent.security.actor import ActorContext


def _scope(actor: ActorContext) -> CatalogScope:
    if actor.subject is None:
        raise CatalogManagementError("FORBIDDEN")
    return CatalogScope(actor.tenant_id, actor.customer_id, actor.subject)


class CatalogManagementService:
    def __init__(self, repository: CatalogManagementRepository) -> None:
        self._repository = repository

    async def access(self, *, actor: ActorContext) -> CatalogAccessView:
        if actor.subject is None:
            return CatalogAccessView(None)
        return await self._repository.get_access(_scope(actor))

    async def create(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        sku: str,
        name: str,
        description: str,
        price_minor: int,
        currency: str,
        images: tuple[ProductImageReference, ...] | None = None,
        category: ProductCategory | None = None,
        specifications: dict[str, object] | None = None,
    ) -> CatalogMutationResult:
        scope = _scope(actor)
        return await self._repository.execute(
            scope,
            CatalogCommand(
                "create",
                client_request_id,
                trace_id,
                sku=sku,
                content=ProductContent(
                    name, description, price_minor, currency, images, category, specifications,
                ),
            ),
        )

    async def update(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        product_id: UUID,
        expected_version: int,
        name: str,
        description: str,
        price_minor: int,
        currency: str,
        images: tuple[ProductImageReference, ...] | None = None,
        category: ProductCategory | None = None,
        specifications: dict[str, object] | None = None,
    ) -> CatalogMutationResult:
        scope = _scope(actor)
        return await self._repository.execute(
            scope,
            CatalogCommand(
                "update",
                client_request_id,
                trace_id,
                product_id,
                expected_version,
                content=ProductContent(
                    name, description, price_minor, currency, images, category, specifications,
                ),
            ),
        )

    async def publish(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        product_id: UUID,
        expected_version: int,
    ) -> CatalogMutationResult:
        return await self._transition(
            actor,
            client_request_id,
            trace_id,
            product_id,
            expected_version,
            "publish",
        )

    async def unpublish(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        product_id: UUID,
        expected_version: int,
    ) -> CatalogMutationResult:
        return await self._transition(
            actor,
            client_request_id,
            trace_id,
            product_id,
            expected_version,
            "unpublish",
        )

    async def remove(
        self, *, actor: ActorContext, client_request_id: UUID, trace_id: UUID,
        product_id: UUID, expected_version: int,
    ) -> CatalogRemovalResult:
        if (not isinstance(product_id, UUID) or not isinstance(client_request_id, UUID)
                or not isinstance(trace_id, UUID) or type(expected_version) is not int
                or not 1 <= expected_version < 9_000_000_000_000):
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        return await self._repository.remove_product(
            _scope(actor), product_id, expected_version, client_request_id, trace_id,
        )

    async def archive(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        product_id: UUID,
        expected_version: int,
    ) -> CatalogMutationResult:
        return await self._transition(
            actor,
            client_request_id,
            trace_id,
            product_id,
            expected_version,
            "archive",
        )

    async def _transition(
        self,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        product_id: UUID,
        expected_version: int,
        operation: CatalogOperation,
    ) -> CatalogMutationResult:
        return await self._repository.execute(
            _scope(actor),
            CatalogCommand(
                operation,
                client_request_id,
                trace_id,
                product_id,
                expected_version,
            ),
        )

    async def list_products(
        self,
        *,
        actor: ActorContext,
        limit: int = 20,
        cursor: str | None = None,
    ) -> CatalogProductPage:
        validate_catalog_page(limit)
        scope = _scope(actor)
        return await self._repository.list_products(
            scope, limit, decode_catalog_cursor(scope, cursor)
        )

    async def get_product(self, *, actor: ActorContext, product_id: UUID) -> CatalogProductView:
        if not isinstance(product_id, UUID):
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        return await self._repository.get_product(_scope(actor), product_id)

    async def list_audit(
        self,
        *,
        actor: ActorContext,
        product_id: UUID,
        limit: int = 20,
        cursor: str | None = None,
    ) -> CatalogAuditPage:
        validate_catalog_page(limit)
        if not isinstance(product_id, UUID):
            raise CatalogManagementError("INVALID_CATALOG_INPUT")
        scope = _scope(actor)
        return await self._repository.list_audit(
            scope,
            product_id,
            limit,
            decode_catalog_cursor(scope, cursor, product_id),
        )
