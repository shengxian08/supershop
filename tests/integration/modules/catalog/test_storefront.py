import base64
import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.contracts import CatalogManagementError
from ecommerce_agent.commerce.storefront import StorefrontService
from ecommerce_agent.infrastructure.database.models import ProductRow
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_storefront import (
    SqlAlchemyStorefrontRepository,
)
from ecommerce_agent.modules.catalog.management import ProductCategory
from ecommerce_agent.security.actor import ActorContext
from tests.integration.modules.catalog.test_catalog_management import (
    FOREIGN,
    MANAGER,
    TENANT,
    create,
    edit,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_storefront_only_exposes_published_snapshot_and_own_tenant(
    service: CatalogManagementService, factory: async_sessionmaker[AsyncSession],
) -> None:
    storefront = StorefrontService(SqlAlchemyStorefrontRepository(factory))
    created = await create(service)
    product_id = created.product.product_id
    assert not (await storefront.list_products(actor=MANAGER)).items
    with pytest.raises(CatalogManagementError, match="not found"):
        await storefront.get_product(actor=MANAGER, product_id=product_id)
    published = await service.publish(
        actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(),
        product_id=product_id, expected_version=1,
    )
    changed = await edit(service, published)
    visible = await storefront.get_product(actor=MANAGER, product_id=product_id)
    assert visible.name == "Initial" and visible.price_minor == 100
    assert not hasattr(visible, "version") and not hasattr(visible, "draft_revision")
    assert not (await storefront.list_products(actor=FOREIGN)).items
    with pytest.raises(CatalogManagementError, match="not found"):
        await storefront.get_product(actor=FOREIGN, product_id=product_id)
    await service.unpublish(
        actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(),
        product_id=product_id, expected_version=changed.product.version,
    )
    assert not (await storefront.list_products(actor=MANAGER)).items


async def test_storefront_keyset_passes_1000_and_binds_tenant_and_search(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    storefront = StorefrontService(SqlAlchemyStorefrontRepository(factory))
    async with factory.begin() as session:
        await session.execute(insert(ProductRow), [
            {"tenant_id": TENANT, "id": uuid4(), "sku": f"SKU-{i:04}",
             "name": "100% cotton" if i == 0 else "Other",
             "description": "Published", "price_minor": i, "currency": "CNY",
             "is_active": True}
            for i in range(1001)
        ])
    page = await storefront.list_products(actor=MANAGER, limit=50)
    assert len(page.items) == 50 and page.has_more and page.next_cursor
    for kwargs in ({"actor": FOREIGN}, {"actor": MANAGER, "query": "Other"}):
        with pytest.raises(CatalogManagementError, match="invalid"):
            await storefront.list_products(**kwargs, cursor=page.next_cursor)
    ids = [item.product_id for item in page.items]
    while page.has_more:
        page = await storefront.list_products(actor=MANAGER, limit=50, cursor=page.next_cursor)
        ids.extend(item.product_id for item in page.items)
    assert len(ids) == len(set(ids)) == 1001
    assert page.next_cursor is None
    literal = await storefront.list_products(actor=MANAGER, query="%")
    assert len(literal.items) == 1 and literal.items[0].name == "100% cotton"


async def test_storefront_category_filters_before_paging_and_binds_cursor(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    storefront = StorefrontService(SqlAlchemyStorefrontRepository(factory))
    async with factory.begin() as session:
        await session.execute(insert(ProductRow), [
            {"tenant_id": TENANT, "id": uuid4(), "sku": f"MATCH-{i:03}",
             "name": "shared term", "description": "Published", "price_minor": i,
             "currency": "CNY", "category": "digital" if i % 2 == 0 else "home",
             "is_active": True}
            for i in range(50)
        ] + [
            {"tenant_id": FOREIGN.tenant_id if i == 0 else TENANT,
             "id": uuid4(), "sku": f"MATCH-X-{i}", "name": "shared term",
             "description": "Hidden", "price_minor": 1, "currency": "CNY",
             "category": "digital", "is_active": i == 0,
             "archived_at": datetime.now(UTC) if i == 2 else None}
            for i in range(3)
        ])
    page = await storefront.list_products(actor=MANAGER, query="shared", category="digital")
    assert len(page.items) == 20 and page.has_more and page.next_cursor
    assert all(item.category == "digital" for item in page.items)
    decoded = json.loads(base64.urlsafe_b64decode(page.next_cursor))
    assert decoded["v"] == 2 and decoded["category"] == "digital"
    cases: tuple[tuple[ActorContext, str, ProductCategory | None], ...] = (
        (MANAGER, "shared", "home"),
        (MANAGER, "", "digital"),
        (FOREIGN, "shared", "digital"),
        (MANAGER, "shared", None),
    )
    for actor, query, category in cases:
        with pytest.raises(CatalogManagementError, match="invalid"):
            await storefront.list_products(
                actor=actor, query=query, category=category, cursor=page.next_cursor,
            )
    last = await storefront.list_products(
        actor=MANAGER, query="shared", category="digital", cursor=page.next_cursor,
    )
    assert len(last.items) == 5 and not last.has_more
    assert [item.sku for item in page.items + last.items] == [
        f"MATCH-{i:03}" for i in range(0, 50, 2)
    ]
    old = base64.urlsafe_b64encode(json.dumps({
        "v": 1, "kind": "storefront", "tenant": str(TENANT),
        "query": hashlib.sha256(b"shared").hexdigest(), "sku": "MATCH-001",
        "id": str(uuid4()),
    }).encode()).decode()
    assert (await storefront.list_products(actor=MANAGER, query="shared", cursor=old)).items
    with pytest.raises(CatalogManagementError, match="invalid"):
        await storefront.list_products(
            actor=MANAGER, query="shared", category="digital", cursor=old,
        )


@pytest.mark.parametrize("parameters", [
    {"query": "x" * 201}, {"query": "\x00"}, {"limit": True}, {"limit": 0},
    {"cursor": "invalid"}, {"cursor": "x" * 2049},
    {"category": "invalid"},
], ids=["long-query", "control", "boolean-limit", "zero-limit", "cursor", "long-cursor",
        "category"])
async def test_storefront_validates_before_storage(
    factory: async_sessionmaker[AsyncSession], parameters: dict[str, Any],
) -> None:
    storefront = StorefrontService(SqlAlchemyStorefrontRepository(factory))
    with pytest.raises(CatalogManagementError, match="invalid"):
        await storefront.list_products(actor=MANAGER, **parameters)
