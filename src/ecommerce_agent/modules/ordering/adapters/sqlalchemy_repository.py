from uuid import UUID

from sqlalchemy import or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.models import (
    OrderItemRow,
    OrderRow,
    ShipmentEventRow,
    ShipmentRow,
)
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from ecommerce_agent.modules.ordering.models import (
    OrderItemView,
    OrderStatus,
    OrderStatusView,
    OrderView,
    ShipmentEventView,
    ShipmentStatus,
    ShipmentView,
)


class SqlAlchemyOrderQueryRepository:
    """PostgreSQL adapter for the ordering query port."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_for_customer(
        self,
        tenant_id: UUID,
        customer_id: UUID,
        order_no: str,
        *,
        subject: str | None = None,
    ) -> OrderView | None:
        async with self._session_factory() as session:
            order = (
                await session.execute(
                    select(
                        OrderRow.id,
                        OrderRow.order_no,
                        OrderRow.status,
                        OrderRow.created_at,
                        OrderRow.currency,
                        OrderRow.total_amount_minor,
                    )
                    .outerjoin(
                        CheckoutRow,
                        (CheckoutRow.tenant_id == OrderRow.tenant_id)
                        & (CheckoutRow.order_id == OrderRow.id),
                    )
                    .where(
                        OrderRow.tenant_id == tenant_id,
                        OrderRow.customer_id == customer_id,
                        OrderRow.order_no == order_no,
                        or_(CheckoutRow.order_id.is_(None), CheckoutRow.actor_subject == subject),
                    )
                )
            ).one_or_none()
            if order is None:
                return None

            item_rows = (
                await session.execute(
                    select(
                        OrderItemRow.line_no,
                        OrderItemRow.sku_snapshot,
                        OrderItemRow.product_name_snapshot,
                        OrderItemRow.quantity,
                        OrderItemRow.unit_price_minor,
                    )
                    .where(
                        OrderItemRow.tenant_id == tenant_id,
                        OrderItemRow.order_id == order.id,
                    )
                    .order_by(OrderItemRow.line_no)
                    .limit(51)
                )
            ).all()
            items = tuple(
                OrderItemView(
                    line_no=item.line_no,
                    sku_snapshot=item.sku_snapshot,
                    product_name_snapshot=item.product_name_snapshot,
                    quantity=item.quantity,
                    unit_price_minor=item.unit_price_minor,
                )
                for item in item_rows[:50]
            )
            result = OrderView(
                order_no=order.order_no,
                status=OrderStatus(order.status),
                created_at=order.created_at,
                currency=order.currency,
                total_amount_minor=order.total_amount_minor,
                items=items,
                items_has_more=len(item_rows) > 50,
            )
        return result

    async def get_status_for_customer(
        self,
        tenant_id: UUID,
        customer_id: UUID,
        order_no: str,
        *,
        subject: str | None = None,
    ) -> OrderStatusView | None:
        # One statement gives a consistent order/shipment/event snapshot, including
        # callers whose session is bound to an existing transaction or savepoint.
        shipment = (
            select(
                ShipmentRow.id.label("shipment_id"),
                ShipmentRow.carrier,
                ShipmentRow.tracking_number,
                ShipmentRow.status.label("shipment_status"),
                ShipmentRow.estimated_delivery_at,
            )
            .where(ShipmentRow.tenant_id == tenant_id, ShipmentRow.order_id == OrderRow.id)
            .order_by(ShipmentRow.created_at.desc(), ShipmentRow.id.desc())
            .limit(1)
            .correlate(OrderRow)
            .lateral("latest_shipment")
        )
        event = (
            select(
                ShipmentEventRow.description,
                ShipmentEventRow.occurred_at,
                ShipmentEventRow.location,
            )
            .where(
                ShipmentEventRow.tenant_id == tenant_id,
                ShipmentEventRow.shipment_id == shipment.c.shipment_id,
            )
            .order_by(ShipmentEventRow.occurred_at.desc(), ShipmentEventRow.id.desc())
            .limit(1)
            .correlate(shipment)
            .lateral("latest_event")
        )
        async with self._session_factory() as session:
            order = (
                await session.execute(
                    select(OrderRow.order_no, OrderRow.status, shipment, event)
                    .select_from(OrderRow)
                    .outerjoin(
                        CheckoutRow,
                        (CheckoutRow.tenant_id == OrderRow.tenant_id)
                        & (CheckoutRow.order_id == OrderRow.id),
                    )
                    .outerjoin(shipment, true())
                    .outerjoin(event, true())
                    .where(
                        OrderRow.tenant_id == tenant_id,
                        OrderRow.customer_id == customer_id,
                        OrderRow.order_no == order_no,
                        or_(CheckoutRow.order_id.is_(None), CheckoutRow.actor_subject == subject),
                    )
                )
            ).one_or_none()
            if order is None:
                return None

            if order.shipment_id is None:
                return OrderStatusView(
                    order_no=order.order_no,
                    status=OrderStatus(order.status),
                    shipment=None,
                )

            latest_event = None
            if order.description is not None:
                latest_event = ShipmentEventView(
                    description=order.description,
                    occurred_at=order.occurred_at,
                    location=order.location,
                )

            return OrderStatusView(
                order_no=order.order_no,
                status=OrderStatus(order.status),
                shipment=ShipmentView(
                    carrier=order.carrier,
                    tracking_number=order.tracking_number,
                    status=ShipmentStatus(order.shipment_status),
                    latest_event=latest_event,
                    estimated_delivery_at=order.estimated_delivery_at,
                ),
            )
