import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import (
    CartChange,
    CartView,
    CheckoutInput,
    InventoryAdjustment,
    OrderAfterSale,
    PurchaseError,
    PurchaseScope,
    ShippingAddress,
    scope,
)
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow, InventoryRow
from ecommerce_agent.modules.catalog.management import ProductImageReference
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    create,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def address() -> ShippingAddress:
    return ShippingAddress(
        recipient="测试收件人",
        phone="13800000000",
        country="CN",
        region="浙江",
        city="杭州",
        address_line="测试地址 1 号",
        postal_code="",
    )


async def stocked(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    quantity: int = 5,
) -> tuple[PostgresPurchasingRepository, UUID]:
    product = (await create(service)).product
    await service.publish(
        actor=MANAGER,
        product_id=product.product_id,
        expected_version=product.version,
        client_request_id=uuid4(),
        trace_id=uuid4(),
    )
    repo = PostgresPurchasingRepository(factory)
    stock = await repo.adjust(
        scope(MANAGER),
        product.product_id,
        InventoryAdjustment(
            client_request_id=uuid4(), expected_version=0, delta=quantity, reason="首次入库"
        ),
        uuid4(),
    )
    assert stock.available == quantity
    return repo, product.product_id


async def test_cart_checkout_reserves_once_preserves_prices_and_cancel_releases(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, product_id = await stocked(factory, service)
    cart = await repo.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(), expected_version=0, product_id=product_id, quantity=2
        ),
        uuid4(),
    )
    command = CheckoutInput(
        client_request_id=uuid4(),
        cart_version=cart.version,
        quote_digest=cart.quote_digest,
        shipping=address(),
    )
    orders = await asyncio.gather(
        *(repo.checkout(scope(MANAGER), command, uuid4()) for _ in range(3))
    )
    assert len({item.order_id for item in orders}) == 1
    assert orders[0].status == "pending_payment" and orders[0].items[0].quantity == 2
    stock = await repo.inventory(scope(MANAGER), product_id)
    assert stock.on_hand == 5 and stock.reserved == 2 and stock.available == 3
    assert not (await repo.cart(scope(MANAGER))).items
    await repo.cancel(scope(MANAGER), orders[0].order_id, uuid4())
    await repo.cancel(scope(MANAGER), orders[0].order_id, uuid4())
    assert (await repo.inventory(scope(MANAGER), product_id)).available == 5
    replay = await repo.checkout(scope(MANAGER), command, uuid4())
    assert replay.order_id == orders[0].order_id and replay.status == "cancelled"
    assert replay.items == orders[0].items
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(OrderRow)) == 1


async def test_concurrent_buyers_cannot_oversell(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, product_id = await stocked(factory, service, quantity=1)
    commands = []
    for buyer in (MANAGER, EDITOR):
        cart = await repo.change_cart(
            scope(buyer),
            CartChange(
                client_request_id=uuid4(), expected_version=0, product_id=product_id, quantity=1
            ),
            uuid4(),
        )
        commands.append(
            (
                scope(buyer),
                CheckoutInput(
                    client_request_id=uuid4(),
                    cart_version=cart.version,
                    quote_digest=cart.quote_digest,
                    shipping=address(),
                ),
            )
        )
    results = await asyncio.gather(
        *(repo.checkout(who, cmd, uuid4()) for who, cmd in commands), return_exceptions=True
    )
    assert sum(not isinstance(item, Exception) for item in results) == 1
    errors = [item for item in results if isinstance(item, PurchaseError)]
    assert len(errors) == 1 and errors[0].code == "STOCK_INSUFFICIENT"
    assert (await repo.inventory(scope(MANAGER), product_id)).reserved == 1


@pytest.mark.parametrize(
    "reason", ["price", "archived", "address", "foreign", "rollback", "expired"]
)
async def test_checkout_boundaries(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    reason: str,
) -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow

    repo, product_id = await stocked(factory, service)
    cart = await repo.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(), expected_version=0, product_id=product_id, quantity=1
        ),
        uuid4(),
    )
    command = CheckoutInput(
        client_request_id=uuid4(),
        cart_version=cart.version,
        quote_digest=cart.quote_digest,
        shipping=address(),
    )
    if reason == "address":
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ShippingAddress.model_validate({**address().model_dump(), "recipient": "bad\x00name"})
        return
    async with factory.begin() as session:
        if reason == "price":
            await session.execute(update(ProductRow).values(price_minor=101))
        if reason == "archived":
            await session.execute(update(ProductRow).values(is_active=False))
        if reason == "rollback":
            await session.execute(
                text(
                    "ALTER TABLE inventory_events ADD CONSTRAINT fail_reserve "
                    "CHECK (operation <> 'reserve') NOT VALID"
                )
            )
    if reason in {"foreign", "expired"}:
        order = await repo.checkout(scope(MANAGER), command, uuid4())
        if reason == "foreign":
            with pytest.raises(PurchaseError):
                await repo.order(scope(FOREIGN), order.order_id)
            with pytest.raises(PurchaseError):
                await repo.cancel(scope(EDITOR), order.order_id, uuid4())
            assert not (await repo.orders(scope(EDITOR))).items
            return
        async with factory.begin() as session:
            await session.execute(
                update(CheckoutRow).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert await repo.expire() == 1
        assert await repo.expire() == 0
        assert (await repo.order(scope(MANAGER), order.order_id)).cancelled_reason == "expired"
        assert (await repo.inventory(scope(MANAGER), product_id)).available == 5
        return
    try:
        with pytest.raises(PurchaseError):
            await repo.checkout(scope(MANAGER), command, uuid4())
    finally:
        if reason == "rollback":
            async with factory.begin() as session:
                await session.execute(
                    text("ALTER TABLE inventory_events DROP CONSTRAINT fail_reserve")
                )
    assert len((await repo.cart(scope(MANAGER))).items) == 1
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(OrderRow)) == 0
        stock = await session.get(InventoryRow, (MANAGER.tenant_id, product_id))
        assert stock is not None and stock.reserved == 0


async def test_initial_cart_read_does_not_mix_new_lines_with_absent_header(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, product_id = await stocked(factory, service)
    entered, release = asyncio.Event(), asyncio.Event()

    class PausedCartRead(PostgresPurchasingRepository):
        first = True

        async def _cart_view(
            self, session: AsyncSession, who: PurchaseScope, version: int
        ) -> CartView:
            if self.first:
                self.first = False
                entered.set()
                await release.wait()
            return await super()._cart_view(session, who, version)

    repo = PausedCartRead(factory)
    read = asyncio.create_task(repo.cart(scope(MANAGER)))
    await asyncio.wait_for(entered.wait(), timeout=3)
    write = asyncio.create_task(
        repo.change_cart(
            scope(MANAGER),
            CartChange(
                client_request_id=uuid4(),
                expected_version=0,
                product_id=product_id,
                quantity=1,
            ),
            uuid4(),
        )
    )
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(write), timeout=0.75)
    finally:
        release.set()
        await asyncio.gather(read, write)
    assert (await read).version == 0 and not (await read).items
    assert (await write).version == 1


async def test_agent_order_queries_apply_checkout_subject_scope(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.modules.ordering.adapters.sqlalchemy_repository import (
        SqlAlchemyOrderQueryRepository,
    )
    from ecommerce_agent.modules.ordering.errors import OrderNotFoundError
    from ecommerce_agent.modules.ordering.queries import (
        GetOrderQuery,
        GetOrderStatusQuery,
        OrderQueryService,
    )
    from ecommerce_agent.security.actor import ActorContext

    repo, product_id = await stocked(factory, service)
    cart = await repo.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(),
            expected_version=0,
            product_id=product_id,
            quantity=1,
        ),
        uuid4(),
    )
    order = await repo.checkout(
        scope(MANAGER),
        CheckoutInput(
            client_request_id=uuid4(),
            cart_version=cart.version,
            quote_digest=cart.quote_digest,
            shipping=address(),
        ),
        uuid4(),
    )
    queries = OrderQueryService(SqlAlchemyOrderQueryRepository(factory))
    intruder = ActorContext(MANAGER.tenant_id, MANAGER.customer_id, "another-subject")
    for actor in (intruder, ActorContext(MANAGER.tenant_id, MANAGER.customer_id)):
        with pytest.raises(OrderNotFoundError):
            await queries.get_order(actor=actor, query=GetOrderQuery(order.order_no))
        with pytest.raises(OrderNotFoundError):
            await queries.get_order_status(actor=actor, query=GetOrderStatusQuery(order.order_no))
    assert (await queries.get_order(actor=MANAGER, query=GetOrderQuery(order.order_no))).items
    status = await queries.get_order_status(
        actor=MANAGER,
        query=GetOrderStatusQuery(order.order_no),
    )
    assert status.shipment is None


async def test_inventory_authorization_replay_and_reserved_floor(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow

    repo, product_id = await stocked(factory, service)
    adjustment = InventoryAdjustment(
        client_request_id=uuid4(),
        expected_version=1,
        delta=2,
        reason="追加库存",
    )
    with pytest.raises(PurchaseError, match="Commerce") as forbidden:
        await repo.adjust(scope(EDITOR), product_id, adjustment, uuid4())
    assert forbidden.value.code == "PURCHASE_FORBIDDEN"
    first = await repo.adjust(scope(MANAGER), product_id, adjustment, uuid4())
    assert await repo.adjust(scope(MANAGER), product_id, adjustment, uuid4()) == first
    with pytest.raises(PurchaseError) as conflict:
        await repo.adjust(
            scope(MANAGER), product_id, adjustment.model_copy(update={"delta": 3}), uuid4()
        )
    assert conflict.value.code == "PURCHASE_CONFLICT"
    cart = await repo.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(),
            expected_version=0,
            product_id=product_id,
            quantity=3,
        ),
        uuid4(),
    )
    await repo.checkout(
        scope(MANAGER),
        CheckoutInput(
            client_request_id=uuid4(),
            cart_version=cart.version,
            quote_digest=cart.quote_digest,
            shipping=address(),
        ),
        uuid4(),
    )
    with pytest.raises(PurchaseError) as floor:
        await repo.adjust(
            scope(MANAGER),
            product_id,
            InventoryAdjustment(
                client_request_id=uuid4(),
                expected_version=3,
                delta=-5,
                reason="盘点",
            ),
            uuid4(),
        )
    assert floor.value.code == "STOCK_INSUFFICIENT"
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.actor_subject == MANAGER.subject,
            )
            .values(is_active=False)
        )
    with pytest.raises(PurchaseError) as revoked:
        await repo.adjust(scope(MANAGER), product_id, adjustment, uuid4())
    assert revoked.value.code == "PURCHASE_FORBIDDEN"


async def test_final_receipt_failure_rolls_back_entire_checkout(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.infrastructure.database.purchasing_models import (
        InventoryEventRow,
        StockReservationRow,
    )

    repo, product_id = await stocked(factory, service)
    cart = await repo.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(),
            expected_version=0,
            product_id=product_id,
            quantity=1,
        ),
        uuid4(),
    )
    async with factory.begin() as session:
        await session.execute(
            text(
                "ALTER TABLE purchase_receipts ADD CONSTRAINT fail_checkout_receipt "
                "CHECK (kind <> 'checkout') NOT VALID"
            )
        )
    try:
        with pytest.raises(PurchaseError) as failure:
            await repo.checkout(
                scope(MANAGER),
                CheckoutInput(
                    client_request_id=uuid4(),
                    cart_version=cart.version,
                    quote_digest=cart.quote_digest,
                    shipping=address(),
                ),
                uuid4(),
            )
        assert failure.value.code == "PURCHASE_STORAGE_UNAVAILABLE"
    finally:
        async with factory.begin() as session:
            await session.execute(
                text("ALTER TABLE purchase_receipts DROP CONSTRAINT fail_checkout_receipt")
            )
    assert await repo.cart(scope(MANAGER)) == cart
    assert (await repo.inventory(scope(MANAGER), product_id)).reserved == 0
    async with factory() as session:
        for model in (OrderRow, CheckoutRow, StockReservationRow):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
        assert await session.scalar(select(func.count()).select_from(InventoryEventRow)) == 1


async def test_concurrent_expiry_and_cancel_release_each_reservation_once(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, product_id = await stocked(factory, service, quantity=10)
    orders = []
    for _ in range(6):
        before = await repo.cart(scope(MANAGER))
        cart = await repo.change_cart(
            scope(MANAGER),
            CartChange(
                client_request_id=uuid4(),
                expected_version=before.version,
                product_id=product_id,
                quantity=1,
            ),
            uuid4(),
        )
        orders.append(
            await repo.checkout(
                scope(MANAGER),
                CheckoutInput(
                    client_request_id=uuid4(),
                    cart_version=cart.version,
                    quote_digest=cart.quote_digest,
                    shipping=address(),
                ),
                uuid4(),
            )
        )
    async with factory.begin() as session:
        await session.execute(
            update(CheckoutRow).values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    await asyncio.gather(
        repo.expire(),
        repo.expire(),
        *(repo.cancel(scope(MANAGER), order.order_id, uuid4()) for order in orders),
    )
    stock = await repo.inventory(scope(MANAGER), product_id)
    assert stock.available == 10 and stock.reserved == 0
    events = await repo.inventory_events(scope(MANAGER), product_id)
    assert len([event for event in events if event.operation == "release"]) == 6
    assert await repo.expire() == 0


async def test_order_listing_does_not_mix_status_before_and_after_cancellation(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.commerce.purchasing import PurchaseOrder

    repo, product_id = await stocked(factory, service)
    cart = await repo.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(),
            expected_version=0,
            product_id=product_id,
            quantity=1,
        ),
        uuid4(),
    )
    order = await repo.checkout(
        scope(MANAGER),
        CheckoutInput(
            client_request_id=uuid4(),
            cart_version=cart.version,
            quote_digest=cart.quote_digest,
            shipping=address(),
        ),
        uuid4(),
    )
    entered, release = asyncio.Event(), asyncio.Event()

    class PausedList(PostgresPurchasingRepository):
        async def _order_view(
            self,
            session: AsyncSession,
            row: CheckoutRow,
            images: Mapping[UUID, tuple[ProductImageReference, ...]] | None = None,
            aftersales: Mapping[UUID, OrderAfterSale] | None = None,
            hidden_from_customer: bool | None = None,
        ) -> PurchaseOrder:
            entered.set()
            await release.wait()
            return await super()._order_view(
                session, row, images, aftersales, hidden_from_customer,
            )

    listing = asyncio.create_task(PausedList(factory).orders(scope(MANAGER)))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        await repo.cancel(scope(MANAGER), order.order_id, uuid4())
    finally:
        release.set()
    page = await listing
    result = page.items[0]
    assert result.status == "cancelled" and result.cancelled_reason == "user"
    assert page.cursor_for(result) == f"0:{order.order_id}"


@pytest.mark.parametrize("mixed_currency", [False, True])
async def test_multiple_products_with_reversed_input_and_currency_boundary(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    mixed_currency: bool,
) -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow

    repo, first_id = await stocked(factory, service, quantity=1)
    second = (await create(service, sku="SKU-SECOND")).product
    await service.publish(
        actor=MANAGER,
        product_id=second.product_id,
        expected_version=second.version,
        client_request_id=uuid4(),
        trace_id=uuid4(),
    )
    await repo.adjust(
        scope(MANAGER),
        second.product_id,
        InventoryAdjustment(
            client_request_id=uuid4(),
            expected_version=0,
            delta=1,
            reason="second product",
        ),
        uuid4(),
    )
    if mixed_currency:
        async with factory.begin() as session:
            await session.execute(
                update(ProductRow)
                .where(
                    ProductRow.id == second.product_id,
                )
                .values(currency="USD")
            )
    commands = []
    for actor, products in (
        (MANAGER, (first_id, second.product_id)),
        (EDITOR, (second.product_id, first_id)),
    ):
        for version, product_id in enumerate(products):
            change = CartChange(
                client_request_id=uuid4(),
                expected_version=version,
                product_id=product_id,
                quantity=1,
            )
            cart = await repo.change_cart(scope(actor), change, uuid4())
            assert await repo.change_cart(scope(actor), change, uuid4()) == cart
        if mixed_currency:
            assert cart.currency is None and cart.total_amount_minor is None
        commands.append(
            (
                scope(actor),
                CheckoutInput(
                    client_request_id=uuid4(),
                    cart_version=cart.version,
                    quote_digest=cart.quote_digest,
                    shipping=address(),
                ),
            )
        )
    results = await asyncio.gather(
        *(repo.checkout(actor, command, uuid4()) for actor, command in commands),
        return_exceptions=True,
    )
    errors = [item for item in results if isinstance(item, PurchaseError)]
    assert len(errors) == (2 if mixed_currency else 1)
    assert {error.code for error in errors} == {
        "INVALID_PURCHASE" if mixed_currency else "STOCK_INSUFFICIENT"
    }
    assert (await repo.inventory(scope(MANAGER), first_id)).reserved == int(not mixed_currency)


async def test_order_pages_advance_without_duplicates_and_reject_foreign_cursor(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    repo, product_id = await stocked(factory, service, quantity=1)
    expected = set()
    for _ in range(22):
        current = await repo.cart(scope(MANAGER))
        cart = await repo.change_cart(
            scope(MANAGER),
            CartChange(
                client_request_id=uuid4(),
                expected_version=current.version,
                product_id=product_id,
                quantity=1,
            ),
            uuid4(),
        )
        order = await repo.checkout(
            scope(MANAGER),
            CheckoutInput(
                client_request_id=uuid4(),
                cart_version=cart.version,
                quote_digest=cart.quote_digest,
                shipping=address(),
            ),
            uuid4(),
        )
        expected.add(order.order_id)
        await repo.cancel(scope(MANAGER), order.order_id, uuid4())
    first = await repo.orders(scope(MANAGER))
    assert len(first.items) == 20 and first.has_more and first.next_cursor is not None
    second = await repo.orders(scope(MANAGER), first.next_cursor)
    assert len(second.items) == 2 and not second.has_more and second.next_cursor is None
    assert {order.order_id for order in (*first.items, *second.items)} == expected
    with pytest.raises(PurchaseError) as denied:
        await repo.orders(scope(EDITOR), first.next_cursor)
    assert denied.value.code == "PURCHASE_NOT_FOUND"
