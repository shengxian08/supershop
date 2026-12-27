from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.shopping import read_published_specifications
from ecommerce_agent.execution.trace import traced
from ecommerce_agent.infrastructure.database.models import ProductRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.modules.catalog.management import ProductImageReference
from ecommerce_agent.modules.catalog.models import (
    ProductDetailView,
    ProductSearchItemView,
    ProductSearchView,
)

_OFFSET_LIMIT = 1_000
_IMAGES = TypeAdapter(tuple[ProductImageReference, ...])


def _literal_ilike_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class SqlAlchemyCatalogQueryRepository:
    """PostgreSQL adapter for the active, tenant-scoped catalog query port."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @traced("db", "SQL 读取所属范围内商品", inputs=("query", "limit", "offset"))
    async def search_products(
        self,
        tenant_id: UUID,
        query: str,
        limit: int,
        offset: int,
    ) -> ProductSearchView:
        pattern = _literal_ilike_pattern(query)
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(
                        ProductRow.id,
                        ProductRow.sku,
                        ProductRow.name,
                        ProductRow.price_minor,
                        ProductRow.currency,
                        ProductRow.images,
                    )
                    .where(
                        ProductRow.tenant_id == tenant_id,
                        ProductRow.is_active.is_(True),
                        or_(
                            ProductRow.name.ilike(pattern, escape="\\"),
                            ProductRow.sku.ilike(pattern, escape="\\"),
                        ),
                    )
                    .order_by(ProductRow.sku, ProductRow.id)
                    .offset(offset)
                    .limit(limit + 1)
                )
            ).all()
            items = tuple(
                ProductSearchItemView(
                    product_id=row.id,
                    sku=row.sku,
                    name=row.name,
                    price_minor=row.price_minor,
                    currency=row.currency,
                    images=_IMAGES.validate_python(row.images),
                )
                for row in rows[:limit]
            )
            has_more = len(rows) > limit
            next_offset = offset + limit if has_more and offset + limit <= _OFFSET_LIMIT else None
        return ProductSearchView(
            items=items,
            has_more=has_more,
            next_offset=next_offset,
        )

    @traced("db", "SQL 读取商品详情", inputs=("product_id",))
    async def get_product_detail(
        self,
        tenant_id: UUID,
        product_id: UUID,
    ) -> ProductDetailView | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(
                        ProductRow.id,
                        ProductRow.sku,
                        ProductRow.name,
                        ProductRow.description,
                        ProductRow.price_minor,
                        ProductRow.currency,
                        ProductRow.specifications,
                        ProductRow.images,
                        (InventoryRow.on_hand - InventoryRow.reserved).label("available"),
                        func.clock_timestamp().label("observed_at"),
                    ).outerjoin(
                        InventoryRow,
                        (InventoryRow.tenant_id == ProductRow.tenant_id)
                        & (InventoryRow.product_id == ProductRow.id),
                    ).where(
                        ProductRow.tenant_id == tenant_id,
                        ProductRow.id == product_id,
                        ProductRow.is_active.is_(True),
                        ProductRow.archived_at.is_(None),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            result = ProductDetailView(
                product_id=row.id,
                sku=row.sku,
                name=row.name,
                description=row.description,
                price_minor=row.price_minor,
                currency=row.currency,
                specifications=read_published_specifications(row.specifications),
                available=row.available,
                observed_at=row.observed_at,
                images=_IMAGES.validate_python(row.images),
            )
        return result
