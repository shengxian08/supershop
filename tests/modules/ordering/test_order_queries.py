from datetime import UTC, datetime
from uuid import UUID

import pytest

from ecommerce_agent.modules.ordering.errors import OrderNotFoundError
from ecommerce_agent.modules.ordering.models import (
    OrderItemView,
    OrderStatus,
    OrderStatusView,
    OrderView,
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
from tests.fakes.order_queries import (
    FakeOrderDetailRecord,
    FakeOrderQueryRepository,
    FakeOrderStatusRecord,
)

TENANT_A = UUID("00000000-0000-0000-0000-000000000001")
TENANT_B = UUID("00000000-0000-0000-0000-000000000002")
CUSTOMER_A = UUID("00000000-0000-0000-0000-000000000101")
CUSTOMER_B = UUID("00000000-0000-0000-0000-000000000102")


def shipped_order_view(order_no: str = "10086") -> OrderStatusView:
    return OrderStatusView(
        order_no=order_no,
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


def order_view(order_no: str = "10086") -> OrderView:
    return OrderView(
        order_no=order_no,
        status=OrderStatus.SHIPPED,
        created_at=datetime(2026, 8, 30, 1, 0, tzinfo=UTC),
        currency="CNY",
        total_amount_minor=12_345,
        items=(
            OrderItemView(
                line_no=1,
                sku_snapshot="SKU-1",
                product_name_snapshot="First product",
                quantity=2,
                unit_price_minor=4_000,
            ),
            OrderItemView(
                line_no=2,
                sku_snapshot="SKU-2",
                product_name_snapshot="Second product",
                quantity=1,
                unit_price_minor=4_345,
            ),
        ),
        items_has_more=False,
    )


@pytest.mark.asyncio
async def test_customer_can_get_owned_order_detail_with_actor_scope() -> None:
    expected = order_view()
    repository = FakeOrderQueryRepository(
        detail_records=[FakeOrderDetailRecord(TENANT_A, CUSTOMER_A, expected)]
    )
    service = OrderQueryService(repository)

    result = await service.get_order(
        actor=ActorContext(TENANT_A, CUSTOMER_A),
        query=GetOrderQuery(order_no="10086"),
    )

    assert result == expected
    assert repository.detail_calls == [(TENANT_A, CUSTOMER_A, "10086")]


@pytest.mark.asyncio
async def test_order_detail_hides_foreign_or_missing_orders_with_same_safe_error() -> None:
    repository = FakeOrderQueryRepository(
        detail_records=[FakeOrderDetailRecord(TENANT_A, CUSTOMER_A, order_view())]
    )
    service = OrderQueryService(repository)

    for actor in (ActorContext(TENANT_A, CUSTOMER_B), ActorContext(TENANT_B, CUSTOMER_A)):
        with pytest.raises(OrderNotFoundError) as captured:
            await service.get_order(actor=actor, query=GetOrderQuery(order_no="10086"))

        assert captured.value.code == "ORDER_NOT_FOUND"
        assert str(captured.value) == "Order was not found."


@pytest.mark.asyncio
async def test_legacy_order_detail_keeps_missing_money_as_null() -> None:
    legacy = OrderView(
        order_no="legacy-1",
        status=OrderStatus.PROCESSING,
        created_at=datetime(2026, 8, 31, 3, 0, tzinfo=UTC),
        currency=None,
        total_amount_minor=None,
        items=(),
        items_has_more=False,
    )
    service = OrderQueryService(
        FakeOrderQueryRepository(
            detail_records=[FakeOrderDetailRecord(TENANT_A, CUSTOMER_A, legacy)]
        )
    )

    result = await service.get_order(
        actor=ActorContext(TENANT_A, CUSTOMER_A),
        query=GetOrderQuery(order_no="legacy-1"),
    )

    assert result.currency is None
    assert result.total_amount_minor is None


@pytest.mark.asyncio
async def test_customer_can_get_owned_order_status() -> None:
    expected = shipped_order_view()
    repository = FakeOrderQueryRepository(
        [FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, expected)]
    )
    service = OrderQueryService(repository)

    result = await service.get_order_status(
        actor=ActorContext(TENANT_A, CUSTOMER_A),
        query=GetOrderStatusQuery(order_no="10086"),
    )

    assert result == expected


@pytest.mark.asyncio
async def test_order_without_shipment_is_a_valid_status_result() -> None:
    expected = OrderStatusView(
        order_no="10087",
        status=OrderStatus.PROCESSING,
        shipment=None,
    )
    repository = FakeOrderQueryRepository(
        [FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, expected)]
    )
    service = OrderQueryService(repository)

    result = await service.get_order_status(
        actor=ActorContext(TENANT_A, CUSTOMER_A),
        query=GetOrderStatusQuery(order_no="10087"),
    )

    assert result.shipment is None


@pytest.mark.asyncio
async def test_missing_order_raises_safe_not_found() -> None:
    service = OrderQueryService(FakeOrderQueryRepository())

    with pytest.raises(OrderNotFoundError) as captured:
        await service.get_order_status(
            actor=ActorContext(TENANT_A, CUSTOMER_A),
            query=GetOrderStatusQuery(order_no="10086"),
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert captured.value.order_no == "10086"
    assert str(captured.value) == "Order was not found."


@pytest.mark.asyncio
async def test_order_owned_by_another_customer_is_not_visible() -> None:
    repository = FakeOrderQueryRepository(
        [FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, shipped_order_view())]
    )
    service = OrderQueryService(repository)

    with pytest.raises(OrderNotFoundError) as captured:
        await service.get_order_status(
            actor=ActorContext(TENANT_A, CUSTOMER_B),
            query=GetOrderStatusQuery(order_no="10086"),
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert str(captured.value) == "Order was not found."


@pytest.mark.asyncio
async def test_order_owned_by_another_tenant_is_not_visible() -> None:
    repository = FakeOrderQueryRepository(
        [FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, shipped_order_view())]
    )
    service = OrderQueryService(repository)

    with pytest.raises(OrderNotFoundError) as captured:
        await service.get_order_status(
            actor=ActorContext(TENANT_B, CUSTOMER_A),
            query=GetOrderStatusQuery(order_no="10086"),
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert str(captured.value) == "Order was not found."
