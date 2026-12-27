from collections.abc import AsyncIterator
from uuid import UUID

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.models import ProductRow, TenantRow
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_repository import (
    SqlAlchemyCatalogQueryRepository,
)
from ecommerce_agent.modules.catalog.errors import ProductNotFoundError
from ecommerce_agent.modules.catalog.queries import (
    CatalogQueryService,
    GetProductDetailQuery,
)
from ecommerce_agent.security.actor import ActorContext

TENANT_A = UUID("00000000-0000-0000-0000-000000000001")
TENANT_B = UUID("00000000-0000-0000-0000-000000000002")
CUSTOMER = UUID("00000000-0000-0000-0000-000000000101")
SHARED_PRODUCT_ID = UUID("40000000-0000-0000-0000-000000000001")


@pytest_asyncio.fixture
async def session_factory(
    migrated_postgres_url: str,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    async with factory() as session:
        await session.execute(text("TRUNCATE products, customers, tenants CASCADE"))
        await session.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


async def seed_catalog(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add_all([TenantRow(id=TENANT_A), TenantRow(id=TENANT_B)])
        await session.flush()
        session.add_all(
            [
                ProductRow(
                    tenant_id=TENANT_A,
                    id=SHARED_PRODUCT_ID,
                    sku="A-001",
                    name="Alpha",
                    description="A",
                    price_minor=100,
                    currency="CNY",
                    is_active=True,
                ),
                ProductRow(
                    tenant_id=TENANT_A,
                    id=UUID("40000000-0000-0000-0000-000000000002"),
                    sku="A-002",
                    name="100% Pure",
                    description="Percent",
                    price_minor=200,
                    currency="CNY",
                    is_active=True,
                ),
                ProductRow(
                    tenant_id=TENANT_A,
                    id=UUID("40000000-0000-0000-0000-000000000003"),
                    sku="A_003",
                    name="Under_score",
                    description="Underscore",
                    price_minor=300,
                    currency="CNY",
                    is_active=True,
                ),
                ProductRow(
                    tenant_id=TENANT_A,
                    id=UUID("40000000-0000-0000-0000-000000000004"),
                    sku=r"A\\004",
                    name=r"Back\\slash",
                    description="Backslash",
                    price_minor=400,
                    currency="CNY",
                    is_active=True,
                ),
                ProductRow(
                    tenant_id=TENANT_A,
                    id=UUID("40000000-0000-0000-0000-000000000005"),
                    sku="A-005",
                    name="Alpha unavailable",
                    description="Inactive",
                    price_minor=500,
                    currency="CNY",
                    is_active=False,
                ),
                ProductRow(
                    tenant_id=TENANT_B,
                    id=SHARED_PRODUCT_ID,
                    sku="A-001",
                    name="Alpha foreign",
                    description="Foreign",
                    price_minor=600,
                    currency="CNY",
                    is_active=True,
                ),
                ProductRow(
                    tenant_id=TENANT_B,
                    id=UUID("40000000-0000-0000-0000-000000000007"),
                    sku="A-002",
                    name="Duplicate sku foreign",
                    description="Foreign",
                    price_minor=700,
                    currency="CNY",
                    is_active=True,
                ),
            ]
        )
        await session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_search_is_tenant_scoped_active_only_literal_and_stably_paginated(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_catalog(session_factory)
    repository = SqlAlchemyCatalogQueryRepository(session_factory)

    first_page = await repository.search_products(TENANT_A, "a", limit=2, offset=0)
    second_page = await repository.search_products(TENANT_A, "a", limit=2, offset=2)
    percent = await repository.search_products(TENANT_A, "%", limit=5, offset=0)
    underscore = await repository.search_products(TENANT_A, "_", limit=5, offset=0)
    backslash = await repository.search_products(TENANT_A, "\\", limit=5, offset=0)

    assert [item.sku for item in first_page.items] == ["A-001", "A-002"]
    assert first_page.has_more is True
    assert first_page.next_offset == 2
    assert [item.sku for item in second_page.items] == [r"A\\004", "A_003"]
    assert second_page.has_more is False
    assert second_page.next_offset is None
    assert [item.sku for item in percent.items] == ["A-002"]
    assert [item.sku for item in underscore.items] == ["A_003"]
    assert [item.sku for item in backslash.items] == [r"A\\004"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_detail_allows_same_uuid_only_in_current_tenant(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_catalog(session_factory)
    service = CatalogQueryService(SqlAlchemyCatalogQueryRepository(session_factory))

    detail = await service.get_product_detail(
        actor=ActorContext(TENANT_A, CUSTOMER),
        query=GetProductDetailQuery(product_id=SHARED_PRODUCT_ID),
    )

    assert detail.name == "Alpha"
    assert detail.price_minor == 100
    foreign_only = UUID("40000000-0000-0000-0000-000000000007")
    with pytest.raises(ProductNotFoundError):
        await service.get_product_detail(
            actor=ActorContext(TENANT_A, CUSTOMER),
            query=GetProductDetailQuery(product_id=foreign_only),
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_search_at_offset_cap_has_more_without_an_unusable_next_offset(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(TenantRow(id=TENANT_A))
        await session.flush()
        session.add_all(
            [
                ProductRow(
                    tenant_id=TENANT_A,
                    id=UUID(int=500_000 + index),
                    sku=f"BOUNDARY-{index:04d}",
                    name="Pagination boundary",
                    description="Pagination boundary fixture",
                    price_minor=index,
                    currency="CNY",
                    is_active=True,
                )
                for index in range(1_002)
            ]
        )
        await session.commit()

    result = await SqlAlchemyCatalogQueryRepository(session_factory).search_products(
        TENANT_A,
        "boundary",
        limit=1,
        offset=1_000,
    )

    assert len(result.items) == 1
    assert result.has_more is True
    assert result.next_offset is None


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_values",
    (
        {"sku": ""},
        {"name": ""},
        {"description": ""},
        {"price_minor": -1},
        {"currency": "cny"},
    ),
)
async def test_database_rejects_each_invalid_catalog_value(
    session_factory: async_sessionmaker[AsyncSession],
    invalid_values: dict[str, object],
) -> None:
    async with session_factory() as session:
        session.add(TenantRow(id=TENANT_A))
        await session.flush()
        values: dict[str, object] = {
            "tenant_id": TENANT_A,
            "id": SHARED_PRODUCT_ID,
            "sku": "SKU",
            "name": "Name",
            "description": "Description",
            "price_minor": 1,
            "currency": "CNY",
            "is_active": True,
        }
        values.update(invalid_values)
        session.add(ProductRow(**values))
        with pytest.raises(IntegrityError):
            await session.flush()
