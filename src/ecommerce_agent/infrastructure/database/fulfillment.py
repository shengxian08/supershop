"""Fulfillment writes share order locks with payment settlement and purchasing."""

from typing import Any, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import String, and_, case, func, or_, select, true, tuple_
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.fulfillment import (
    DispatchInput,
    FulfillmentEvent,
    FulfillmentShipment,
    FulfillmentView,
    ManagedOrderFacts,
    ManagedOrderItem,
    ManagedOrderShipment,
    MerchantNotification,
    MerchantNotificationPage,
    MerchantOrderDetail,
    MerchantOrderPage,
    MerchantOrderSummary,
    ReceiveInput,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseLine, PurchaseScope
from ecommerce_agent.infrastructure.database.aftersales import assert_no_active_aftersale
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow
from ecommerce_agent.infrastructure.database.fulfillment_models import FulfillmentActionRow
from ecommerce_agent.infrastructure.database.merchant_notification_models import (
    MerchantNotificationReadRow,
    MerchantOrderNotificationRow,
)
from ecommerce_agent.infrastructure.database.models import OrderRow, ShipmentEventRow, ShipmentRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import (
    PostgresPurchasingRepository,
    _digest,
    _safe,
)
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    PurchaseReceiptRow,
)

_STATES = ("paid", "processing", "shipped", "delivered", "refund_pending", "refunded")
_AWAITING_DISPATCH = ("paid", "processing")


class PostgresFulfillmentRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(factory)

    @_safe
    async def lookup(
        self,
        who: PurchaseScope,
        *,
        order_id: UUID | None = None,
        order_no: str | None = None,
    ) -> ManagedOrderFacts:
        if (order_id is None) == (order_no is None):
            raise PurchaseError("INVALID_PURCHASE")
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            shipment = (
                select(
                    ShipmentRow.status.label("shipment_status"),
                    ShipmentRow.carrier,
                    ShipmentRow.tracking_number,
                )
                .where(
                    ShipmentRow.tenant_id == OrderRow.tenant_id, ShipmentRow.order_id == OrderRow.id
                )
                .order_by(
                    ShipmentRow.created_at.desc(),
                    ShipmentRow.id.desc(),
                )
                .limit(1)
                .lateral()
            )
            query = (
                select(
                    OrderRow.id.label("order_id"),
                    OrderRow.order_no,
                    OrderRow.status,
                    OrderRow.currency,
                    OrderRow.total_amount_minor,
                    CheckoutRow.items,
                    shipment.c.shipment_status,
                    shipment.c.carrier,
                    shipment.c.tracking_number,
                )
                .join(
                    CheckoutRow,
                    (CheckoutRow.tenant_id == OrderRow.tenant_id)
                    & (CheckoutRow.order_id == OrderRow.id),
                )
                .outerjoin(shipment, true())
                .where(
                    OrderRow.tenant_id == who.tenant_id,
                    OrderRow.id == order_id
                    if order_id is not None
                    else OrderRow.order_no == order_no,
                )
            )
            found = (await session.execute(query)).mappings().one_or_none()
            if found is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            raw_items = found["items"]
            items = tuple(
                ManagedOrderItem.model_validate(
                    PurchaseLine.model_validate(item).model_dump(mode="json", exclude={"images"}),
                )
                for item in raw_items[:20]
            )
            return ManagedOrderFacts.model_validate(
                {
                    "order_id": found["order_id"],
                    "order_no": found["order_no"],
                    "status": found["status"],
                    "currency": found["currency"],
                    "total_amount_minor": found["total_amount_minor"],
                    "items": items,
                    "items_has_more": len(raw_items) > 20,
                    "shipment": ManagedOrderShipment.model_validate(
                        {
                            "status": found["shipment_status"],
                            "carrier": found["carrier"],
                            "tracking_number": found["tracking_number"],
                        }
                    )
                    if found["shipment_status"] is not None
                    else None,
                }
            )

    async def _summaries(
        self,
        session: AsyncSession,
        tenant: UUID,
        rows: list[tuple[OrderRow, list[dict[str, Any]]]],
    ) -> tuple[MerchantOrderSummary, ...]:
        lines = [tuple(PurchaseLine.model_validate(item) for item in items) for _, items in rows]
        images = await self._db._line_images(
            session, tenant, (line.product_id for items in lines for line in items)
        )
        return tuple(
            MerchantOrderSummary(
                order_id=row.id,
                order_no=row.order_no,
                status=cast(Any, row.status),
                currency=row.currency or "",
                total_amount_minor=row.total_amount_minor or 0,
                created_at=row.created_at,
                items=tuple(
                    line.model_copy(update={"images": images.get(line.product_id, ())})
                    for line in items
                ),
            )
            for (row, _), items in zip(rows, lines, strict=True)
        )

    async def _checkout(
        self, session: AsyncSession, who: PurchaseScope, order_id: UUID
    ) -> CheckoutRow:
        row = await session.get(CheckoutRow, (who.tenant_id, order_id), with_for_update=True)
        if row is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        return row

    async def _view(self, session: AsyncSession, checkout: CheckoutRow) -> FulfillmentView:
        actions = (
            await session.scalars(
                select(FulfillmentActionRow)
                .where(
                    FulfillmentActionRow.tenant_id == checkout.tenant_id,
                    FulfillmentActionRow.order_id == checkout.order_id,
                )
                .order_by(FulfillmentActionRow.occurred_at, FulfillmentActionRow.operation)
            )
        ).all()
        if not actions:
            return FulfillmentView(order_id=checkout.order_id, shipment=None, events=())
        shipment = await session.get(ShipmentRow, (checkout.tenant_id, actions[0].shipment_id))
        if shipment is None or shipment.order_id != checkout.order_id:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        return FulfillmentView(
            order_id=checkout.order_id,
            shipment=FulfillmentShipment(
                shipment_id=shipment.id,
                carrier=shipment.carrier,
                tracking_number=shipment.tracking_number,
                status=cast(Literal["label_created", "delivered"], shipment.status),
                source="customer_confirmed"
                if actions[-1].operation == "receive"
                else "merchant_recorded",
                created_at=shipment.created_at,
                updated_at=actions[-1].occurred_at,
            ),
            events=tuple(
                FulfillmentEvent(
                    operation=cast(Literal["dispatch", "receive"], a.operation),
                    occurred_at=a.occurred_at,
                )
                for a in actions
            ),
        )

    async def _replay(
        self, session: AsyncSession, who: PurchaseScope, request_id: UUID, fingerprint: str
    ) -> bool:
        old = await session.scalar(
            select(FulfillmentActionRow).where(
                FulfillmentActionRow.tenant_id == who.tenant_id,
                FulfillmentActionRow.actor_customer_id == who.customer_id,
                FulfillmentActionRow.actor_subject == who.subject,
                FulfillmentActionRow.request_id == request_id,
            )
        )
        if old is not None and old.fingerprint != fingerprint:
            raise PurchaseError("PURCHASE_CONFLICT")
        return old is not None

    async def _record(
        self,
        session: AsyncSession,
        who: PurchaseScope,
        order_id: UUID,
        shipment_id: UUID,
        request_id: UUID,
        fingerprint: str,
        operation: str,
        trace_id: UUID,
    ) -> None:
        now = await self._db._clock(session)
        session.add(
            FulfillmentActionRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                order_id=order_id,
                shipment_id=shipment_id,
                actor_customer_id=who.customer_id,
                actor_subject=who.subject,
                request_id=request_id,
                fingerprint=fingerprint,
                operation=operation,
                trace_id=trace_id,
                occurred_at=now,
            )
        )
        session.add(
            ShipmentEventRow(
                tenant_id=who.tenant_id,
                id=uuid4(),
                shipment_id=shipment_id,
                description="商家已登记发货，等待承运商物流更新"  # noqa: RUF001
                if operation == "dispatch"
                else "顾客已确认收货",
                occurred_at=now,
                location=None,
            )
        )
        await session.flush()

    @_safe
    async def orders(
        self,
        who: PurchaseScope,
        cursor: str | None = None,
        *,
        dispatchable_only: bool = False,
    ) -> MerchantOrderPage:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            query = (
                select(OrderRow, CheckoutRow.items)
                .join(
                    CheckoutRow,
                    (CheckoutRow.tenant_id == OrderRow.tenant_id)
                    & (CheckoutRow.order_id == OrderRow.id),
                )
                .join(
                    PaymentRow,
                    (PaymentRow.tenant_id == OrderRow.tenant_id)
                    & (PaymentRow.order_id == OrderRow.id),
                )
                .where(
                    OrderRow.tenant_id == who.tenant_id,
                    OrderRow.status.in_(_STATES),
                    CheckoutRow.reservation_status == "consumed",
                    PaymentRow.state == "paid",
                )
            )
            priority = case((OrderRow.status.in_(_AWAITING_DISPATCH), 0), else_=1)
            anchor_query = query
            if dispatchable_only:
                # Match lock_dispatch prerequisites in SQL before the page limit.
                query = query.where(
                    OrderRow.status == "paid",
                    PaymentRow.amount_minor == OrderRow.total_amount_minor,
                    PaymentRow.currency == OrderRow.currency,
                    ~select(ShipmentRow.id)
                    .where(
                        ShipmentRow.tenant_id == OrderRow.tenant_id,
                        ShipmentRow.order_id == OrderRow.id,
                    )
                    .exists(),
                    ~select(AfterSaleRow.id)
                    .where(
                        AfterSaleRow.tenant_id == OrderRow.tenant_id,
                        AfterSaleRow.order_id == OrderRow.id,
                        AfterSaleRow.status.not_in(("rejected", "withdrawn")),
                    )
                    .exists(),
                    ~select(PurchaseReceiptRow.request_id)
                    .where(
                        PurchaseReceiptRow.tenant_id == CheckoutRow.tenant_id,
                        PurchaseReceiptRow.customer_id == CheckoutRow.customer_id,
                        PurchaseReceiptRow.actor_subject == CheckoutRow.actor_subject,
                        PurchaseReceiptRow.kind == "cancel",
                        PurchaseReceiptRow.result["order_id"].astext
                        == sql_cast(OrderRow.id, String),
                    )
                    .exists(),
                )
            if cursor is not None:
                phase, separator, identifier = cursor.partition(":")
                try:
                    anchor_id = UUID(identifier)
                except ValueError as cause:
                    raise PurchaseError("PURCHASE_NOT_FOUND") from cause
                if not separator or phase not in ("0", "1"):
                    raise PurchaseError("PURCHASE_NOT_FOUND")
                anchor = (
                    await session.execute(anchor_query.where(OrderRow.id == anchor_id))
                ).first()
                if anchor is None:
                    raise PurchaseError("PURCHASE_NOT_FOUND")
                query = query.where(
                    or_(
                        priority > int(phase),
                        and_(
                            priority == int(phase),
                            tuple_(OrderRow.created_at, OrderRow.id)
                            < (anchor[0].created_at, anchor_id),
                        ),
                    )
                )
            rows = (
                await session.execute(
                    query.order_by(
                        priority,
                        OrderRow.created_at.desc(),
                        OrderRow.id.desc(),
                    ).limit(21)
                )
            ).all()
            items = await self._summaries(session, who.tenant_id, [(r[0], r[1]) for r in rows[:20]])
            return MerchantOrderPage(
                items=items,
                has_more=len(rows) > 20,
                next_cursor=(
                    f"{0 if items[-1].status in _AWAITING_DISPATCH else 1}:{items[-1].order_id}"
                )
                if len(rows) > 20
                else None,
            )

    def _notice_query(self, who: PurchaseScope) -> Any:
        n, r = MerchantOrderNotificationRow, MerchantNotificationReadRow
        return (
            select(n, OrderRow, CheckoutRow.items, r.read_at)
            .join(OrderRow, (OrderRow.tenant_id == n.tenant_id) & (OrderRow.id == n.order_id))
            .join(
                CheckoutRow,
                (CheckoutRow.tenant_id == n.tenant_id) & (CheckoutRow.order_id == n.order_id),
            )
            .outerjoin(
                r,
                (r.tenant_id == n.tenant_id)
                & (r.order_id == n.order_id)
                & (r.actor_customer_id == who.customer_id)
                & (r.actor_subject == who.subject),
            )
            .where(n.tenant_id == who.tenant_id)
        )

    @_safe
    async def notifications(
        self,
        who: PurchaseScope,
        cursor: str | None = None,
    ) -> MerchantNotificationPage:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            n = MerchantOrderNotificationRow
            query = self._notice_query(who)
            counts = query.subquery()
            unread, pending_dispatch = (
                await session.execute(
                    select(
                        func.count().filter(counts.c.read_at.is_(None)),
                        func.count().filter(counts.c.status.in_(_AWAITING_DISPATCH)),
                    )
                )
            ).one()
            priority = case((OrderRow.status.in_(_AWAITING_DISPATCH), 0), else_=1)
            if cursor is not None:
                phase, separator, identifier = cursor.partition(":")
                try:
                    anchor_id = UUID(identifier)
                except ValueError as cause:
                    raise PurchaseError("PURCHASE_NOT_FOUND") from cause
                if not separator or phase not in ("0", "1"):
                    raise PurchaseError("PURCHASE_NOT_FOUND")
                anchor = await session.get(n, (who.tenant_id, anchor_id))
                if anchor is None:
                    raise PurchaseError("PURCHASE_NOT_FOUND")
                # Capture the original bucket in the cursor: shipping the anchor
                # between pages must not skip older orders that still await dispatch.
                query = query.where(
                    or_(
                        priority > int(phase),
                        and_(
                            priority == int(phase),
                            tuple_(n.occurred_at, n.order_id) < (anchor.occurred_at, anchor_id),
                        ),
                    )
                )
            rows = (
                await session.execute(
                    query.order_by(priority, n.occurred_at.desc(), n.order_id.desc()).limit(21)
                )
            ).all()
            summaries = await self._summaries(
                session, who.tenant_id, [(r[1], r[2]) for r in rows[:20]]
            )
            items = tuple(
                MerchantNotification(
                    notification_id=row[0].order_id,
                    occurred_at=row[0].occurred_at,
                    read_at=row[3],
                    order=summary,
                )
                for row, summary in zip(rows[:20], summaries, strict=True)
            )
            return MerchantNotificationPage(
                items=items,
                unread_count=unread or 0,
                pending_dispatch_count=pending_dispatch or 0,
                has_more=len(rows) > 20,
                next_cursor=(
                    f"{0 if items[-1].order.status in _AWAITING_DISPATCH else 1}:"
                    f"{items[-1].notification_id}"
                )
                if len(rows) > 20
                else None,
            )

    @_safe
    async def read_notification(
        self,
        who: PurchaseScope,
        notification_id: UUID,
    ) -> MerchantNotification:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            row = (
                await session.execute(
                    self._notice_query(who).where(
                        MerchantOrderNotificationRow.order_id == notification_id,
                    )
                )
            ).first()
            if row is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            await session.execute(
                insert(MerchantNotificationReadRow)
                .values(
                    tenant_id=who.tenant_id,
                    order_id=notification_id,
                    actor_customer_id=who.customer_id,
                    actor_subject=who.subject,
                    read_at=await self._db._clock(session),
                )
                .on_conflict_do_nothing()
            )
            receipt = await session.get(
                MerchantNotificationReadRow,
                (
                    who.tenant_id,
                    notification_id,
                    who.customer_id,
                    who.subject,
                ),
            )
            assert receipt is not None
            summary = (await self._summaries(session, who.tenant_id, [(row[1], row[2])]))[0]
            return MerchantNotification(
                notification_id=notification_id,
                occurred_at=row[0].occurred_at,
                read_at=receipt.read_at,
                order=summary,
            )

    @_safe
    async def detail(self, who: PurchaseScope, order_id: UUID) -> MerchantOrderDetail:
        async with self._db._transaction() as session:
            await self._db._merchant(session, who, manager=True)
            checkout = await self._checkout(session, who, order_id)
            order = await self._db._order_view(session, checkout)
            if order.status not in _STATES or checkout.reservation_status != "consumed":
                raise PurchaseError("PURCHASE_NOT_FOUND")
            return MerchantOrderDetail(order=order, fulfillment=await self._view(session, checkout))

    @_safe
    async def get(self, who: PurchaseScope, order_id: UUID) -> FulfillmentView:
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            checkout = await self._db._owned_order(session, who, order_id)
            return await self._view(session, checkout)

    @_safe
    async def dispatch(
        self, who: PurchaseScope, order_id: UUID, body: DispatchInput, trace_id: UUID
    ) -> FulfillmentView:
        body = DispatchInput.model_validate(body.model_dump())
        fingerprint = _digest(["dispatch", str(order_id), body.model_dump(mode="json")])
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            await self._db._merchant(session, who, manager=True)
            checkout = await self._checkout(session, who, order_id)
            if await self._replay(session, who, body.client_request_id, fingerprint):
                return await self._view(session, checkout)
            _, order, _ = await self.lock_dispatch(session, who, checkout)
            return await self.dispatch_locked(session, who, checkout, order, body, trace_id)

    async def lock_dispatch(
        self, session: AsyncSession, who: PurchaseScope, checkout: CheckoutRow
    ) -> tuple[CheckoutRow, OrderRow, PaymentRow]:
        """Lock and validate the shared paid-order prerequisites before any dispatch."""
        order_id = checkout.order_id
        payment = await session.scalar(
            select(PaymentRow)
            .where(PaymentRow.tenant_id == who.tenant_id, PaymentRow.order_id == order_id)
            .with_for_update()
        )
        await assert_no_active_aftersale(session, who.tenant_id, order_id)
        order = await session.get(OrderRow, (who.tenant_id, order_id), with_for_update=True)
        if (
            order is None
            or order.status != "paid"
            or checkout.reservation_status != "consumed"
            or payment is None
            or payment.state != "paid"
            or await self._db._cancellation_requested(session, checkout)
            or payment.amount_minor != order.total_amount_minor
            or payment.currency != order.currency
        ):
            raise PurchaseError("ORDER_STATE_CONFLICT")
        existing = await session.scalar(
            select(ShipmentRow.id).where(
                ShipmentRow.tenant_id == who.tenant_id, ShipmentRow.order_id == order_id
            )
        )
        if existing is not None:
            raise PurchaseError("ORDER_STATE_CONFLICT")
        return checkout, order, payment

    async def dispatch_locked(
        self,
        session: AsyncSession,
        who: PurchaseScope,
        checkout: CheckoutRow,
        order: OrderRow,
        body: DispatchInput,
        trace_id: UUID,
    ) -> FulfillmentView:
        """Apply dispatch using prerequisites locked by lock_dispatch in this transaction."""
        order_id = checkout.order_id
        fingerprint = _digest(["dispatch", str(order_id), body.model_dump(mode="json")])
        shipment_id = uuid4()
        session.add(
            ShipmentRow(
                tenant_id=who.tenant_id,
                id=shipment_id,
                order_id=order_id,
                carrier=body.carrier,
                tracking_number=body.tracking_number,
                status="label_created",
                created_at=await self._db._clock(session),
                estimated_delivery_at=None,
            )
        )
        order.status = "shipped"
        await session.flush()
        await self._record(
            session,
            who,
            order_id,
            shipment_id,
            body.client_request_id,
            fingerprint,
            "dispatch",
            trace_id,
        )
        return await self._view(session, checkout)

    @_safe
    async def receive(
        self, who: PurchaseScope, order_id: UUID, body: ReceiveInput, trace_id: UUID
    ) -> FulfillmentView:
        body = ReceiveInput.model_validate(body.model_dump())
        fingerprint = _digest(["receive", str(order_id), body.model_dump(mode="json")])
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            checkout = await self._db._owned_order(session, who, order_id)
            if await self._replay(session, who, body.client_request_id, fingerprint):
                return await self._view(session, checkout)
            await assert_no_active_aftersale(session, who.tenant_id, order_id)
            order = await session.get(OrderRow, (who.tenant_id, order_id), with_for_update=True)
            view = await self._view(session, checkout)
            if (
                order is None
                or order.status != "shipped"
                or checkout.reservation_status != "consumed"
                or view.shipment is None
                or view.shipment.shipment_id != body.shipment_id
            ):
                raise PurchaseError("ORDER_STATE_CONFLICT")
            shipment = await session.get(
                ShipmentRow, (who.tenant_id, body.shipment_id), with_for_update=True
            )
            if shipment is None or shipment.status != "label_created":
                raise PurchaseError("ORDER_STATE_CONFLICT")
            order.status, shipment.status = "delivered", "delivered"
            await self._record(
                session,
                who,
                order_id,
                body.shipment_id,
                body.client_request_id,
                fingerprint,
                "receive",
                trace_id,
            )
            return await self._view(session, checkout)
