from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.models import (
    CustomerRow,
    OrderRow,
    ShipmentEventRow,
    ShipmentRow,
    TenantRow,
)
from ecommerce_agent.modules.ordering.models import OrderStatus, ShipmentStatus

TENANT_A = UUID("00000000-0000-0000-0000-000000000001")
TENANT_B = UUID("00000000-0000-0000-0000-000000000002")
CUSTOMER_A = UUID("00000000-0000-0000-0000-000000000101")
CUSTOMER_B = UUID("00000000-0000-0000-0000-000000000102")
ORDER_A = UUID("10000000-0000-0000-0000-000000000001")
ORDER_B = UUID("10000000-0000-0000-0000-000000000002")
OLD_SHIPMENT = UUID("20000000-0000-0000-0000-000000000001")
LATEST_SHIPMENT = UUID("20000000-0000-0000-0000-000000000002")
OLD_EVENT = UUID("30000000-0000-0000-0000-000000000001")
LATEST_EVENT = UUID("30000000-0000-0000-0000-000000000002")


async def reset_ordering_data(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await session.execute(
            text(
                "TRUNCATE shipment_events, shipments, order_items, orders, "
                "customers, tenants CASCADE"
            )
        )
        await session.commit()


async def seed_shipped_order(
    session_factory: async_sessionmaker[AsyncSession],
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
                order_no="10086",
                status=OrderStatus.SHIPPED.value,
                created_at=datetime(2026, 8, 30, 1, 0, tzinfo=UTC),
            )
        )
        await session.flush()
        session.add_all(
            [
                ShipmentRow(
                    tenant_id=TENANT_A,
                    id=OLD_SHIPMENT,
                    order_id=ORDER_A,
                    carrier="YTO Express",
                    tracking_number="YTO-OLD",
                    status=ShipmentStatus.DELIVERED.value,
                    estimated_delivery_at=None,
                    created_at=datetime(2026, 8, 30, 2, 0, tzinfo=UTC),
                ),
                ShipmentRow(
                    tenant_id=TENANT_A,
                    id=LATEST_SHIPMENT,
                    order_id=ORDER_A,
                    carrier="SF Express",
                    tracking_number="SF1234567890",
                    status=ShipmentStatus.IN_TRANSIT.value,
                    estimated_delivery_at=datetime(2026, 9, 1, 10, 0, tzinfo=UTC),
                    created_at=datetime(2026, 8, 31, 1, 0, tzinfo=UTC),
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                ShipmentEventRow(
                    tenant_id=TENANT_A,
                    id=OLD_EVENT,
                    shipment_id=LATEST_SHIPMENT,
                    description="Departed from Hangzhou",
                    occurred_at=datetime(2026, 8, 31, 1, 30, tzinfo=UTC),
                    location="Hangzhou",
                ),
                ShipmentEventRow(
                    tenant_id=TENANT_A,
                    id=LATEST_EVENT,
                    shipment_id=LATEST_SHIPMENT,
                    description="Arrived at Shanghai distribution center",
                    occurred_at=datetime(2026, 8, 31, 2, 30, tzinfo=UTC),
                    location="Shanghai",
                ),
            ]
        )
        await session.commit()


async def seed_processing_order_without_shipment(
    session_factory: async_sessionmaker[AsyncSession],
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
                order_no="10087",
                status=OrderStatus.PROCESSING.value,
                created_at=datetime(2026, 8, 31, 3, 0, tzinfo=UTC),
            )
        )
        await session.commit()
