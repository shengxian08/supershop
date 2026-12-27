from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow, OrderRow
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from ecommerce_agent.security.actor import ActorContext
from tests.commerce.test_customer_orders_agent import customer_orders
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_pg_owns_only_same_customer_and_subject_without_private_shipping(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    module = customer_orders()
    repository, original, _ = await paid_order(factory, service)
    observed_at = datetime(2026, 10, 10, 9, tzinfo=UTC)
    reader = module.CustomerOrderService(repository, clock=lambda: observed_at)
    page = await reader.read(MANAGER, module.CustomerOrdersQuery())
    assert len(page.items) == 1 and page.items[0].order_id == original.order_id
    assert page.items[0].status == "paid"
    assert page.items[0].item_names == (original.items[0].name,)
    assert page.observed_at == observed_at
    serialized = page.model_dump_json()
    for field in ("shipping", "address", "phone", "recipient", "postal_code", "actor_subject"):
        assert field not in serialized
    assert original.shipping.phone not in serialized
    assert original.shipping.address_line not in serialized
    for actor in (
        EDITOR,
        FOREIGN,
        ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "other-subject"),
    ):
        other = await reader.read(actor, module.CustomerOrdersQuery())
        assert not other.items and not other.has_more and other.next_cursor is None
    async with factory.begin() as session:
        await session.execute(
            update(OrderRow)
            .where(
                OrderRow.tenant_id == MANAGER.tenant_id,
                OrderRow.id == original.order_id,
            )
            .values(status="delivered")
        )
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(is_active=False)
        )
    # Buying identity still owns its order; a catalog role does not grant customer-list access.
    current = await module.CustomerOrderService(repository).read(
        MANAGER, module.CustomerOrdersQuery()
    )
    assert current.items[0].status == "delivered"


async def test_pg_unauthorized_cursor_and_untrusted_identity_never_reveal_an_order(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    module = customer_orders()
    repository, original, _ = await paid_order(factory, service)
    reader = module.CustomerOrderService(repository)
    for actor in (
        EDITOR,
        FOREIGN,
        ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "other-subject"),
    ):
        with pytest.raises(PurchaseError) as error:
            await reader.read(actor, module.CustomerOrdersQuery(cursor=original.order_id))
        assert error.value.code == "PURCHASE_NOT_FOUND"
    for actor in (
        ActorContext(MANAGER.tenant_id, uuid4(), "merchant"),
        ActorContext(uuid4(), MANAGER.customer_id, "merchant"),
        ActorContext(MANAGER.tenant_id, MANAGER.customer_id),
        ActorContext(MANAGER.tenant_id, MANAGER.customer_id, ""),
    ):
        with pytest.raises(PurchaseError) as error:
            await reader.read(actor, module.CustomerOrdersQuery())
        assert error.value.code == "PURCHASE_FORBIDDEN"
    with pytest.raises(PurchaseError) as missing:
        await reader.read(MANAGER, module.CustomerOrdersQuery(cursor=uuid4()))
    assert missing.value.code == "PURCHASE_NOT_FOUND"


async def test_pg_pages_over_the_repository_cap_without_skipping_owned_orders(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    module = customer_orders()
    repository, original, _ = await paid_order(factory, service)
    created_ids = [uuid4() for _ in range(21)]
    async with factory.begin() as session:
        session.add_all(
            [
                OrderRow(
                    tenant_id=MANAGER.tenant_id,
                    id=id_,
                    customer_id=MANAGER.customer_id,
                    order_no=f"PAGING-{index:02}",
                    status="paid",
                    currency=original.currency,
                    total_amount_minor=original.total_amount_minor,
                    created_at=original.created_at + timedelta(seconds=index + 1),
                )
                for index, id_ in enumerate(created_ids)
            ]
        )
        await session.flush()
        session.add_all(
            [
                CheckoutRow(
                    tenant_id=MANAGER.tenant_id,
                    order_id=id_,
                    customer_id=MANAGER.customer_id,
                    actor_subject=MANAGER.subject,
                    trace_id=uuid4(),
                    shipping=original.shipping.model_dump(mode="json"),
                    items=[item.model_dump(mode="json") for item in original.items],
                    created_at=original.created_at + timedelta(seconds=index + 1),
                    expires_at=original.expires_at,
                    reservation_status="consumed",
                    cancelled_reason=None,
                )
                for index, id_ in enumerate(created_ids)
            ]
        )
    reader = module.CustomerOrderService(repository)
    cursor = None
    seen: list[UUID] = []
    sizes = []
    for _ in range(4):
        page = await reader.read(MANAGER, module.CustomerOrdersQuery(cursor=cursor, limit=8))
        sizes.append(len(page.items))
        seen.extend(item.order_id for item in page.items)
        assert len(page.items) <= 8 and "shipping" not in page.model_dump_json()
        if not page.has_more:
            assert page.next_cursor is None
            break
        assert page.next_cursor == f"0:{page.items[-1].order_id}"
        cursor = page.next_cursor
    assert sizes == [8, 8, 6]
    assert seen == [*reversed(created_ids), original.order_id]
    assert len(set(seen)) == 22
    async with factory() as session:
        assert len((await session.scalars(select(CheckoutRow))).all()) == 22
