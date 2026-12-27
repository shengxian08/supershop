from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.models import ProductRow
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_repository import (
    SqlAlchemyCatalogQueryRepository,
)
from ecommerce_agent.modules.catalog.management import ProductImageReference
from tests.integration.modules.catalog.test_sqlalchemy_catalog_query_repository import (
    SHARED_PRODUCT_ID,
    TENANT_A,
    TENANT_B,
    seed_catalog,
    session_factory,
)

__all__ = ["session_factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_query_photos_are_published_and_tenant_scoped(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_catalog(session_factory)
    image = ProductImageReference(uuid4(), "Published photograph")
    async with session_factory.begin() as session:
        row = await session.get(ProductRow, (TENANT_A, SHARED_PRODUCT_ID))
        assert row is not None
        row.images = [{"asset_id": str(image.asset_id), "alt": image.alt}]
    repo = SqlAlchemyCatalogQueryRepository(session_factory)
    search = await repo.search_products(TENANT_A, "Alpha", 10, 0)
    assert search.items[0].images == (image,)
    detail = await repo.get_product_detail(TENANT_A, SHARED_PRODUCT_ID)
    assert detail is not None and detail.images == (image,)
    foreign = await repo.get_product_detail(TENANT_B, SHARED_PRODUCT_ID)
    assert foreign is not None and foreign.images == ()
