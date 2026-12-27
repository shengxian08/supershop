"""Bounded published-field reads; working drafts and merchant audit never enter these DTOs."""

from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import or_, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.shopping import read_published_specifications
from ecommerce_agent.infrastructure.database.models import ProductRow
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import _safe_storage_errors
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_repository import _literal_ilike_pattern
from ecommerce_agent.modules.catalog.management import ProductCategory, ProductImageReference
from ecommerce_agent.modules.catalog.storefront import (
    StorefrontCursor,
    StorefrontDetail,
    StorefrontItem,
    StorefrontPage,
    encode_storefront_cursor,
)

_IMAGES = TypeAdapter(tuple[ProductImageReference, ...])


class SqlAlchemyStorefrontRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @_safe_storage_errors
    async def list_products(
        self,
        tenant_id: UUID,
        query: str,
        limit: int,
        cursor: StorefrontCursor | None,
        category: ProductCategory | None,
    ) -> StorefrontPage:
        statement = select(
            ProductRow.id,
            ProductRow.sku,
            ProductRow.name,
            ProductRow.price_minor,
            ProductRow.currency,
            ProductRow.images,
            ProductRow.category,
        ).where(
            ProductRow.tenant_id == tenant_id,
            ProductRow.is_active.is_(True),
            ProductRow.archived_at.is_(None),
        )
        if query:
            pattern = _literal_ilike_pattern(query)
            statement = statement.where(
                or_(
                    ProductRow.name.ilike(pattern, escape="\\"),
                    ProductRow.sku.ilike(pattern, escape="\\"),
                )
            )
        if category is not None:
            statement = statement.where(ProductRow.category == category)
        if cursor is not None:
            statement = statement.where(
                tuple_(ProductRow.sku, ProductRow.id) > (cursor.sku, cursor.product_id)
            )
        async with self._factory.begin() as session:
            await session.execute(text("SET LOCAL statement_timeout = '5s'"))
            rows = (
                await session.execute(
                    statement.order_by(ProductRow.sku, ProductRow.id).limit(limit + 1)
                )
            ).all()
        items = tuple(
            StorefrontItem(
                row.id,
                row.sku,
                row.name,
                row.price_minor,
                row.currency,
                _IMAGES.validate_python(row.images),
                row.category,
            )
            for row in rows[:limit]
        )
        more = len(rows) > limit
        cursor_value = (
            encode_storefront_cursor(
                tenant_id,
                query,
                StorefrontCursor(items[-1].sku, items[-1].product_id),
                category,
            )
            if more
            else None
        )
        return StorefrontPage(items, more, cursor_value)

    @_safe_storage_errors
    async def get_product(self, tenant_id: UUID, product_id: UUID) -> StorefrontDetail | None:
        async with self._factory.begin() as session:
            await session.execute(text("SET LOCAL statement_timeout = '5s'"))
            row = (
                await session.execute(
                    select(
                        ProductRow.id,
                        ProductRow.sku,
                        ProductRow.name,
                        ProductRow.description,
                        ProductRow.price_minor,
                        ProductRow.currency,
                        ProductRow.images,
                        ProductRow.category,
                        ProductRow.specifications,
                    ).where(
                        ProductRow.tenant_id == tenant_id,
                        ProductRow.id == product_id,
                        ProductRow.is_active.is_(True),
                        ProductRow.archived_at.is_(None),
                    )
                )
            ).one_or_none()
        return (
            StorefrontDetail(
                row.id,
                row.sku,
                row.name,
                row.price_minor,
                row.currency,
                _IMAGES.validate_python(row.images),
                row.category,
                row.description,
                read_published_specifications(row.specifications),
            )
            if row is not None
            else None
        )
