from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.models import (
    CustomerRow,
    OrderItemRow,
    OrderRow,
    TenantRow,
)
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.modules.ordering.adapters.sqlalchemy_repository import (
    SqlAlchemyOrderQueryRepository,
)
from ecommerce_agent.modules.ordering.errors import OrderNotFoundError
from ecommerce_agent.modules.ordering.models import (
    OrderItemView,
    OrderStatus,
    OrderStatusView,
    ShipmentEventView,
    ShipmentStatus,
    ShipmentView,
)
from ecommerce_agent.modules.ordering.queries import (
    GetOrderQuery,
    GetOrderStatusQuery,
    OrderQueryService,
)
from ecommerce_agent.security.actor import ActorContext
from tests.integration.ordering_data import (
    CUSTOMER_A,
    CUSTOMER_B,
    ORDER_A,
    ORDER_B,
    TENANT_A,
    TENANT_B,
    reset_ordering_data,
    seed_processing_order_without_shipment,
    seed_shipped_order,
)


@pytest_asyncio.fixture
async def session_factory(
    migrated_postgres_url: str,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    await reset_ordering_data(factory)
    try:
        yield factory
    finally:
        await engine.dispose()

@pytest.mark.integration
@pytest.mark.asyncio
async def test_owned_order_maps_latest_shipment_and_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_shipped_order(session_factory)
    service = OrderQueryService(SqlAlchemyOrderQueryRepository(session_factory))

    result = await service.get_order_status(
        actor=ActorContext(TENANT_A, CUSTOMER_A),
        query=GetOrderStatusQuery(order_no="10086"),
    )

    assert result == OrderStatusView(
        order_no="10086",
        status=OrderStatus.SHIPPED,
        shipment=ShipmentView(
            carrier="SF Express",
            tracking_number="SF1234567890",
            status=ShipmentStatus.IN_TRANSIT,
            latest_event=ShipmentEventView(
                description="Arrived at Shanghai distribution center",
                occurred_at=datetime(2026, 8, 31, 2, 30, tzinfo=UTC),
                location="Shanghai",
            ),
            estimated_delivery_at=datetime(2026, 9, 1, 10, 0, tzinfo=UTC),
        ),
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_owned_order_without_shipment_returns_none_shipment(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_processing_order_without_shipment(session_factory)
    service = OrderQueryService(SqlAlchemyOrderQueryRepository(session_factory))

    result = await service.get_order_status(
        actor=ActorContext(TENANT_A, CUSTOMER_A),
        query=GetOrderStatusQuery(order_no="10087"),
    )

    assert result == OrderStatusView(
        order_no="10087",
        status=OrderStatus.PROCESSING,
        shipment=None,
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_order_detail_uses_immutable_snapshots_in_line_order_and_bounds_items(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_shipped_order(session_factory)
    async with session_factory() as session:
        session.add_all(
            [
                OrderItemRow(
                    tenant_id=TENANT_A,
                    order_id=ORDER_A,
                    line_no=line_no,
                    sku_snapshot=f"SKU-{line_no:03d}",
                    product_name_snapshot=f"Historical product {line_no}",
                    quantity=1,
                    unit_price_minor=line_no,
                )
                for line_no in range(51, 0, -1)
            ]
        )
        await session.commit()

    service = OrderQueryService(SqlAlchemyOrderQueryRepository(session_factory))
    result = await service.get_order(
        actor=ActorContext(TENANT_A, CUSTOMER_A),
        query=GetOrderQuery(order_no="10086"),
    )

    assert result.order_no == "10086"
    assert result.currency is None
    assert result.total_amount_minor is None
    assert len(result.items) == 50
    assert [item.line_no for item in result.items] == list(range(1, 51))
    assert result.items[0] == OrderItemView(
        line_no=1,
        sku_snapshot="SKU-001",
        product_name_snapshot="Historical product 1",
        quantity=1,
        unit_price_minor=1,
    )
    assert result.items_has_more is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_database_rejects_cross_tenant_order_item_parent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add_all([TenantRow(id=TENANT_A), TenantRow(id=TENANT_B)])
        await session.flush()
        session.add(CustomerRow(tenant_id=TENANT_A, id=CUSTOMER_A))
        await session.flush()
        session.add(
            OrderRow(
                tenant_id=TENANT_A,
                id=ORDER_A,
                customer_id=CUSTOMER_A,
                order_no="owned-order",
                status=OrderStatus.PROCESSING.value,
                created_at=datetime(2026, 8, 31, 4, 0, tzinfo=UTC),
            )
        )
        await session.flush()
        session.add(
            OrderItemRow(
                tenant_id=TENANT_B,
                order_id=ORDER_A,
                line_no=1,
                sku_snapshot="SKU-1",
                product_name_snapshot="Foreign tenant item",
                quantity=1,
                unit_price_minor=1,
            )
        )

        with pytest.raises(IntegrityError):
            await session.flush()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("currency", "total_amount_minor"),
    (("cnY", 100), ("CNY", -1), (None, 100), ("CNY", None)),
)
async def test_database_rejects_invalid_or_partial_order_money(
    session_factory: async_sessionmaker[AsyncSession],
    currency: str | None,
    total_amount_minor: int | None,
) -> None:
    async with session_factory() as session:
        session.add(TenantRow(id=TENANT_A))
        await session.flush()
        session.add(CustomerRow(tenant_id=TENANT_A, id=CUSTOMER_A))
        await session.flush()
        session.add(
            OrderRow(
                tenant_id=TENANT_A,
                id=ORDER_A,
                customer_id=CUSTOMER_A,
                order_no="invalid-money",
                status=OrderStatus.PROCESSING.value,
                created_at=datetime(2026, 8, 31, 4, 0, tzinfo=UTC),
                currency=currency,
                total_amount_minor=total_amount_minor,
            )
        )

        with pytest.raises(IntegrityError):
            await session.flush()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("quantity", (0, -1))
async def test_database_rejects_nonpositive_order_item_quantity(
    session_factory: async_sessionmaker[AsyncSession],
    quantity: int,
) -> None:
    async with session_factory() as session:
        session.add(TenantRow(id=TENANT_A))
        await session.flush()
        session.add(CustomerRow(tenant_id=TENANT_A, id=CUSTOMER_A))
        await session.flush()
        session.add(
            OrderRow(
                tenant_id=TENANT_A,
                id=ORDER_A,
                customer_id=CUSTOMER_A,
                order_no="valid-parent",
                status=OrderStatus.PROCESSING.value,
                created_at=datetime(2026, 8, 31, 4, 0, tzinfo=UTC),
            )
        )
        await session.flush()
        session.add(
            OrderItemRow(
                tenant_id=TENANT_A,
                order_id=ORDER_A,
                line_no=1,
                sku_snapshot="SKU-1",
                product_name_snapshot="Invalid quantity item",
                quantity=quantity,
                unit_price_minor=1,
            )
        )

        with pytest.raises(IntegrityError):
            await session.flush()

@pytest.mark.integration
@pytest.mark.asyncio
async def test_missing_order_maps_to_safe_not_found(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    repository = SqlAlchemyOrderQueryRepository(session_factory)
    repository_result = await repository.get_status_for_customer(
        TENANT_A,
        CUSTOMER_A,
        "does-not-exist",
    )
    service = OrderQueryService(repository)

    assert repository_result is None

    with pytest.raises(OrderNotFoundError) as captured:
        await service.get_order_status(
            actor=ActorContext(TENANT_A, CUSTOMER_A),
            query=GetOrderStatusQuery(order_no="does-not-exist"),
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert str(captured.value) == "Order was not found."


@pytest.mark.integration
@pytest.mark.asyncio
async def test_order_is_not_visible_to_another_customer(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_shipped_order(session_factory)
    service = OrderQueryService(SqlAlchemyOrderQueryRepository(session_factory))

    with pytest.raises(OrderNotFoundError) as captured:
        await service.get_order_status(
            actor=ActorContext(TENANT_A, CUSTOMER_B),
            query=GetOrderStatusQuery(order_no="10086"),
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert str(captured.value) == "Order was not found."


@pytest.mark.integration
@pytest.mark.asyncio
async def test_order_is_not_visible_to_another_tenant(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_shipped_order(session_factory)
    service = OrderQueryService(SqlAlchemyOrderQueryRepository(session_factory))

    with pytest.raises(OrderNotFoundError) as captured:
        await service.get_order_status(
            actor=ActorContext(TENANT_B, CUSTOMER_A),
            query=GetOrderStatusQuery(order_no="10086"),
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert str(captured.value) == "Order was not found."


@pytest.mark.integration
@pytest.mark.asyncio
async def test_database_rejects_cross_tenant_customer_reference(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add_all([TenantRow(id=TENANT_A), TenantRow(id=TENANT_B)])
        await session.flush()
        session.add(CustomerRow(tenant_id=TENANT_A, id=CUSTOMER_A))
        await session.flush()
        session.add(
            OrderRow(
                tenant_id=TENANT_B,
                id=ORDER_B,
                customer_id=CUSTOMER_A,
                order_no="cross-tenant",
                status=OrderStatus.PROCESSING.value,
                created_at=datetime(2026, 8, 31, 4, 0, tzinfo=UTC),
            )
        )

        with pytest.raises(IntegrityError):
            await session.flush()
