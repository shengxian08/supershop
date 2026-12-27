"""Scoped whole-order cases and atomic approval/restocking/refund admission."""

from datetime import timedelta
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import String, cast, func, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import (
    AfterSaleAction,
    AfterSaleDetail,
    AfterSaleEvent,
    AfterSaleInput,
    AfterSalePage,
    AfterSaleProduct,
    AfterSaleReceipt,
    AfterSaleSummary,
    AfterSaleView,
    ReceiptAction,
    RefundCommand,
    RefundError,
    RefundFailure,
    RefundSnapshot,
    RefundWork,
)
from ecommerce_agent.commerce.purchasing import (
    PurchaseError,
    PurchaseLine,
    PurchaseOrder,
    PurchaseScope,
)
from ecommerce_agent.infrastructure.database.aftersales_models import (
    AfterSaleEventRow,
    AfterSaleReceiptRow,
    AfterSaleRow,
    RefundRow,
)
from ecommerce_agent.infrastructure.database.models import OrderRow, ProductRow, ShipmentRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import (
    PostgresPurchasingRepository,
    _digest,
    _safe,
)
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    InventoryRow,
    PurchaseReceiptRow,
    StockReservationRow,
)
from ecommerce_agent.modules.catalog.management import ProductImageReference

_TERMINAL = ("rejected", "withdrawn")
_IMAGES = TypeAdapter(tuple[ProductImageReference, ...])


async def assert_no_active_aftersale(session: AsyncSession, tenant: UUID, order_id: UUID) -> None:
    """Caller holds checkout lock; creation and fulfillment cannot pass concurrently."""
    active = await session.scalar(
        select(AfterSaleRow.id)
        .where(
            AfterSaleRow.tenant_id == tenant,
            AfterSaleRow.order_id == order_id,
            AfterSaleRow.status.not_in(_TERMINAL),
        )
        .limit(1)
    )
    if active is not None:
        raise PurchaseError("ORDER_STATE_CONFLICT")


class PostgresAfterSaleRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(factory)
        self._cancellation_cursors: dict[str, tuple[UUID, UUID]] = {}

    async def _auth(self, session: AsyncSession, who: PurchaseScope, merchant: bool) -> None:
        if merchant:
            await self._db._merchant(session, who, manager=True)
        else:
            await self._db._customer(session, who)

    async def _admission(self, session: AsyncSession, who: PurchaseScope) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"aftersales:{who.tenant_id}"},
        )

    async def _checkout(
        self, session: AsyncSession, who: PurchaseScope, order_id: UUID, merchant: bool
    ) -> CheckoutRow:
        row = await session.get(CheckoutRow, (who.tenant_id, order_id), with_for_update=True)
        if row is None or (
            not merchant
            and (row.customer_id != who.customer_id or row.actor_subject != who.subject)
        ):
            raise PurchaseError("PURCHASE_NOT_FOUND")
        return row

    async def _case(
        self, session: AsyncSession, who: PurchaseScope, case_id: UUID, merchant: bool
    ) -> AfterSaleRow:
        row = await session.get(AfterSaleRow, (who.tenant_id, case_id), with_for_update=True)
        if row is None or (
            not merchant
            and (row.customer_id != who.customer_id or row.actor_subject != who.subject)
        ):
            raise PurchaseError("PURCHASE_NOT_FOUND")
        return row

    async def _identity(
        self, session: AsyncSession, who: PurchaseScope, case_id: UUID, merchant: bool
    ) -> UUID:
        query = select(AfterSaleRow.order_id).where(
            AfterSaleRow.tenant_id == who.tenant_id, AfterSaleRow.id == case_id
        )
        if not merchant:
            query = query.where(
                AfterSaleRow.customer_id == who.customer_id,
                AfterSaleRow.actor_subject == who.subject,
            )
        order_id = await session.scalar(query)
        if order_id is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        return order_id

    async def _payment(self, session: AsyncSession, tenant: UUID, order_id: UUID) -> PaymentRow:
        row = await session.scalar(
            select(PaymentRow)
            .where(PaymentRow.tenant_id == tenant, PaymentRow.order_id == order_id)
            .with_for_update()
        )
        if row is None:
            raise PurchaseError("ORDER_STATE_CONFLICT")
        return row

    async def _refund(self, session: AsyncSession, case: AfterSaleRow) -> RefundRow | None:
        row = await session.scalar(
            select(RefundRow)
            .where(RefundRow.tenant_id == case.tenant_id, RefundRow.case_id == case.id)
            .with_for_update()
        )
        return row

    def _consistent(
        self,
        checkout: CheckoutRow,
        payment: PaymentRow,
        order: OrderRow | None,
        provider_key: str | None,
        case: AfterSaleRow | None = None,
    ) -> None:
        if provider_key is None or payment.provider_key != provider_key:
            raise RefundError("REFUND_UNAVAILABLE")
        if (
            order is None
            or payment.state != "paid"
            or not payment.transaction_id
            or checkout.reservation_status != "consumed"
            or payment.amount_minor != order.total_amount_minor
            or payment.currency != order.currency
            or payment.currency != "CNY"
            or order.customer_id != checkout.customer_id
            or payment.customer_id != checkout.customer_id
            or payment.actor_subject != checkout.actor_subject
            or (
                case is not None
                and (
                    case.payment_id != payment.id
                    or case.amount_minor != payment.amount_minor
                    or case.currency != payment.currency
                    or case.customer_id != checkout.customer_id
                    or case.actor_subject != checkout.actor_subject
                    or case.items != checkout.items
                )
            )
        ):
            raise PurchaseError("ORDER_STATE_CONFLICT")
        lines = tuple(PurchaseLine.model_validate(item) for item in checkout.items)
        if (
            not lines
            or any(
                x.quantity < 1
                or x.quantity > 99
                or x.currency != payment.currency
                or x.unit_price_minor < 0
                or x.line_total_minor != x.quantity * x.unit_price_minor
                for x in lines
            )
            or sum(x.line_total_minor for x in lines) != payment.amount_minor
            or len({x.product_id for x in lines}) != len(lines)
        ):
            raise PurchaseError("ORDER_STATE_CONFLICT")

    async def _products(
        self, session: AsyncSession, tenant: UUID, cases: tuple[AfterSaleRow, ...]
    ) -> dict[UUID, tuple[AfterSaleProduct, ...]]:
        lines = {c.id: tuple(PurchaseLine.model_validate(item) for item in c.items) for c in cases}
        ids = {line.product_id for items in lines.values() for line in items}
        if not ids:
            return {c.id: () for c in cases}
        rows = (await session.execute(select(ProductRow.id, ProductRow.images).where(
            ProductRow.tenant_id == tenant, ProductRow.id.in_(ids),
            ProductRow.is_active.is_(True), ProductRow.archived_at.is_(None),
        ))).all()
        images = {row.id: _IMAGES.validate_python(row.images)[:1] for row in rows}
        return {case_id: tuple(AfterSaleProduct(
            product_id=line.product_id, sku=line.sku, name=line.name, quantity=line.quantity,
            images=images.get(line.product_id, ()),
        ) for line in items) for case_id, items in lines.items()}

    async def _detail(self, session: AsyncSession, case: AfterSaleRow) -> AfterSaleDetail:
        order = await session.get(OrderRow, (case.tenant_id, case.order_id))
        refund = await self._refund(session, case)
        if order is None:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        products = await self._products(session, case.tenant_id, (case,))
        events = (
            await session.scalars(
                select(AfterSaleEventRow)
                .where(
                    AfterSaleEventRow.tenant_id == case.tenant_id,
                    AfterSaleEventRow.case_id == case.id,
                )
                .order_by(AfterSaleEventRow.occurred_at.desc(), AfterSaleEventRow.id.desc())
                .limit(20)
            )
        ).all()
        return AfterSaleDetail(
            case=AfterSaleView.model_validate(
                dict(
                    case_id=case.id,
                    order_id=case.order_id,
                    order_no=case.order_no,
                    status=case.status,
                    order_status=order.status,
                    amount_minor=case.amount_minor,
                    currency=case.currency,
                    reason=case.reason,
                    return_required=case.return_required,
                    cancelled_before_dispatch=case.cancelled_before_dispatch,
                    return_instructions=case.return_instructions,
                    carrier=case.carrier,
                    tracking_no=case.tracking_no,
                    merchant_note=case.merchant_note,
                    restocked=case.restocked,
                    refund_id=refund.id if refund else None,
                    refund_state=refund.state if refund else None,
                    failure_code=refund.failure_code if refund else None,
                    version=case.version,
                    created_at=case.created_at,
                    updated_at=case.updated_at,
                    items=case.items,
                    products=products[case.id],
                )
            ),
            events=tuple(
                AfterSaleEvent.model_validate(
                    dict(
                        event_id=e.id,
                        action=e.action,
                        actor_role=e.actor_role,
                        note=e.note,
                        occurred_at=e.occurred_at,
                    )
                )
                for e in events
            ),
        )

    async def _event(
        self,
        session: AsyncSession,
        case: AfterSaleRow,
        who: PurchaseScope,
        action: str,
        role: str,
        note: str | None,
        trace_id: UUID,
    ) -> None:
        occurred_at = await self._db._clock(session)
        case.updated_at = occurred_at
        session.add(
            AfterSaleEventRow(
                tenant_id=case.tenant_id,
                id=uuid4(),
                case_id=case.id,
                actor_customer_id=who.customer_id,
                actor_subject=who.subject,
                actor_role=role,
                action=action,
                note=note,
                trace_id=trace_id,
                occurred_at=occurred_at,
            )
        )
        await session.flush()

    async def _old(
        self,
        session: AsyncSession,
        who: PurchaseScope,
        request_id: UUID,
        fingerprint: str | None = None,
        merchant: bool | None = None,
    ) -> AfterSaleReceipt | None:
        row = await session.get(
            AfterSaleReceiptRow, (who.tenant_id, who.customer_id, who.subject, request_id)
        )
        if row is None:
            return None
        if row.merchant:
            await self._db._merchant(session, who, manager=True)
        if (fingerprint is not None and row.fingerprint != fingerprint) or (
            merchant is not None and row.merchant != merchant
        ):
            raise PurchaseError("PURCHASE_CONFLICT")
        return AfterSaleReceipt.model_validate(row.result)

    async def _save(
        self,
        session: AsyncSession,
        case: AfterSaleRow,
        who: PurchaseScope,
        request_id: UUID,
        fingerprint: str,
        action: ReceiptAction,
        merchant: bool,
    ) -> AfterSaleReceipt:
        result = AfterSaleReceipt(
            client_request_id=request_id,
            case_id=case.id,
            action=action,
            version=case.version,
            result=await self._detail(session, case),
        )
        session.add(
            AfterSaleReceiptRow(
                tenant_id=who.tenant_id,
                customer_id=who.customer_id,
                actor_subject=who.subject,
                request_id=request_id,
                case_id=case.id,
                merchant=merchant,
                fingerprint=fingerprint,
                result=result.model_dump(mode="json"),
                created_at=await self._db._clock(session),
            )
        )
        await session.flush()
        return result

    @_safe
    async def list(
        self, who: PurchaseScope, merchant: bool = False, cursor: UUID | None = None
    ) -> AfterSalePage:
        async with self._db._transaction() as session:
            await self._auth(session, who, merchant)
            conditions = [AfterSaleRow.tenant_id == who.tenant_id]
            if not merchant:
                conditions.extend([
                    AfterSaleRow.customer_id == who.customer_id,
                    AfterSaleRow.actor_subject == who.subject,
                ])
            query = (
                select(AfterSaleRow, RefundRow.state)
                .outerjoin(
                    RefundRow,
                    (RefundRow.tenant_id == AfterSaleRow.tenant_id)
                    & (RefundRow.case_id == AfterSaleRow.id),
                )
                .where(*conditions)
            )
            if cursor is not None:
                created_at = await session.scalar(
                    select(AfterSaleRow.created_at).where(*conditions, AfterSaleRow.id == cursor)
                )
                if created_at is None:
                    return AfterSalePage(items=(), has_more=False, next_cursor=None)
                query = query.where(
                    tuple_(AfterSaleRow.created_at, AfterSaleRow.id) < (created_at, cursor)
                )
            rows = (await session.execute(
                query.order_by(AfterSaleRow.created_at.desc(), AfterSaleRow.id.desc()).limit(21)
            )).all()
            products = await self._products(session, who.tenant_id, tuple(c for c, _ in rows[:20]))
            items = tuple(
                AfterSaleSummary.model_validate(
                    dict(
                        case_id=c.id,
                        order_id=c.order_id,
                        order_no=c.order_no,
                        status=c.status,
                        amount_minor=c.amount_minor,
                        currency=c.currency,
                        refund_state=state,
                        version=c.version,
                        created_at=c.created_at,
                        updated_at=c.updated_at,
                        products=products[c.id],
                        cancelled_before_dispatch=c.cancelled_before_dispatch,
                    )
                )
                for c, state in rows[:20]
            )
            return AfterSalePage(
                items=items,
                has_more=len(rows) > 20,
                next_cursor=items[-1].case_id if len(rows) > 20 else None,
            )

    @_safe
    async def get(
        self, who: PurchaseScope, case_id: UUID, merchant: bool = False
    ) -> AfterSaleDetail:
        async with self._db._transaction() as session:
            await self._auth(session, who, merchant)
            order_id = await self._identity(session, who, case_id, merchant)
            await self._checkout(session, who, order_id, merchant)
            return await self._detail(session, await self._case(session, who, case_id, merchant))

    @_safe
    async def receipt(self, who: PurchaseScope, request_id: UUID) -> AfterSaleReceipt:
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            result = await self._old(session, who, request_id)
            if result is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            return result

    @_safe
    async def create(
        self,
        who: PurchaseScope,
        order_id: UUID,
        body: AfterSaleInput,
        trace_id: UUID,
        provider_key: str | None,
    ) -> AfterSaleReceipt:
        body = AfterSaleInput.model_validate(body.model_dump())
        async with self._db._transaction() as session:
            return await self.create_in_session(
                session, who, order_id, body, trace_id, provider_key
            )

    async def create_in_session(
        self,
        session: AsyncSession,
        who: PurchaseScope,
        order_id: UUID,
        body: AfterSaleInput,
        trace_id: UUID,
        provider_key: str | None,
    ) -> AfterSaleReceipt:
        """Existing state machine shared by independently confirmed proposals."""
        fingerprint = _digest(["create", str(order_id), body.model_dump(mode="json")])
        await self._db._customer(session, who)
        await self._admission(session, who)
        old = await self._old(session, who, body.client_request_id, fingerprint, False)
        if old is not None:
            return old
        checkout = await self._checkout(session, who, order_id, False)
        if await self._db._cancellation_requested(session, checkout):
            raise PurchaseError("ORDER_STATE_CONFLICT")
        payment = await self._payment(session, who.tenant_id, order_id)
        await assert_no_active_aftersale(session, who.tenant_id, order_id)
        order = await session.get(OrderRow, (who.tenant_id, order_id), with_for_update=True)
        self._consistent(checkout, payment, order, provider_key)
        if order is None or order.status not in ("paid", "processing", "shipped", "delivered"):
            raise PurchaseError("ORDER_STATE_CONFLICT")
        total, count = (
            await session.execute(
                select(func.count(), func.count().filter(AfterSaleRow.order_id == order_id)).where(
                    AfterSaleRow.tenant_id == who.tenant_id
                )
            )
        ).one()
        if total >= 10000 or count >= 20:
            raise PurchaseError("PURCHASE_CAPACITY")
        now = await self._db._clock(session)
        case = AfterSaleRow(
            tenant_id=who.tenant_id,
            id=uuid4(),
            order_id=order_id,
            payment_id=payment.id,
            customer_id=who.customer_id,
            actor_subject=who.subject,
            order_no=order.order_no,
            status="requested",
            amount_minor=payment.amount_minor,
            currency=payment.currency,
            reason=body.reason,
            items=checkout.items,
            return_required=order.status in ("shipped", "delivered"),
            restocked=False,
            version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(case)
        await session.flush()
        await self._event(session, case, who, "create", "customer", None, trace_id)
        return await self._save(
            session, case, who, body.client_request_id, fingerprint, "create", False
        )

    async def _unshipped(self, session: AsyncSession, checkout: CheckoutRow) -> None:
        if await session.scalar(select(ShipmentRow.id).where(
            ShipmentRow.tenant_id == checkout.tenant_id,
            ShipmentRow.order_id == checkout.order_id,
        ).limit(1)) is not None:
            raise PurchaseError("ORDER_STATE_CONFLICT")

    async def _cancel_paid(
        self, session: AsyncSession, checkout: CheckoutRow, payment: PaymentRow,
        order: OrderRow, who: PurchaseScope, trace_id: UUID, provider_key: str | None,
        refund_notify_url: str | None,
    ) -> AfterSaleRow:
        self._consistent(checkout, payment, order, provider_key)
        if order.status not in ("paid", "processing"):
            raise PurchaseError("ORDER_STATE_CONFLICT")
        await self._unshipped(session, checkout)
        await assert_no_active_aftersale(session, who.tenant_id, order.id)
        total, count = (await session.execute(select(
            func.count(), func.count().filter(AfterSaleRow.order_id == order.id),
        ).where(AfterSaleRow.tenant_id == who.tenant_id))).one()
        if total >= 10000 or count >= 20:
            raise PurchaseError("PURCHASE_CAPACITY")
        now = await self._db._clock(session)
        case = AfterSaleRow(
            tenant_id=who.tenant_id, id=uuid4(), order_id=order.id, payment_id=payment.id,
            customer_id=who.customer_id, actor_subject=who.subject, order_no=order.order_no,
            status="requested", amount_minor=payment.amount_minor, currency=payment.currency,
            reason="客户申请发货前取消订单", items=checkout.items, return_required=False,
            cancelled_before_dispatch=True, restocked=False, version=1,
            created_at=now, updated_at=now,
        )
        session.add(case)
        await session.flush()
        await self._event(session, case, who, "create", "customer", None, trace_id)
        await self._queue(session, case, payment, order, who, True, trace_id, refund_notify_url)
        payment.cancel_requested, payment.cancel_reason = True, "user"
        case.version += 1
        await self._event(session, case, who, "approve", "system",
                          "发货前取消自动退款规则", trace_id)
        await session.flush()
        return case

    @_safe
    async def cancel_before_dispatch(
        self, who: PurchaseScope, order_id: UUID, request_id: UUID, trace_id: UUID,
        provider_key: str | None, refund_notify_url: str | None = None,
    ) -> PurchaseOrder:
        fingerprint = _digest(["cancel-before-dispatch", str(order_id)])
        async with self._db._transaction() as session:
            await self._db._owner_lock(session, who)
            await self._admission(session, who)
            # The request cannot alias either an older purchase or manual aftersale receipt.
            old = await self._db._receipt(session, who, request_id, fingerprint)
            await self._old(session, who, request_id, fingerprint, False)
            checkout = await self._checkout(session, who, order_id, False)
            if old is not None:
                return await self._db._order_view(session, checkout)
            payment = await session.scalar(select(PaymentRow).where(
                PaymentRow.tenant_id == who.tenant_id, PaymentRow.order_id == order_id,
            ).with_for_update())
            order = await session.get(OrderRow, (who.tenant_id, order_id), with_for_update=True)
            if order is None:
                raise PurchaseError("PURCHASE_NOT_FOUND")
            accepted = await self._db._cancellation_requested(session, checkout)
            if accepted:
                # The first accepted request owns the operation, including review or completion.
                result = await self._db._order_view(session, checkout)
            else:
                await self._unshipped(session, checkout)
                if order.status == "cancelled" and checkout.reservation_status == "released":
                    result = await self._db._order_view(session, checkout)
                elif order.status == "pending_payment":
                    await assert_no_active_aftersale(session, who.tenant_id, order_id)
                    if payment is None:
                        await self._db._release(session, checkout, "user", trace_id)
                    else:
                        if provider_key is None or payment.provider_key != provider_key:
                            raise RefundError("REFUND_UNAVAILABLE")
                        if (
                            payment.customer_id != who.customer_id
                            or payment.actor_subject != who.subject
                            or payment.amount_minor != order.total_amount_minor
                            or payment.currency != order.currency
                            or checkout.reservation_status != "held"
                            or payment.state not in ("creating", "open", "processing", "review")
                        ):
                            raise PurchaseError("ORDER_STATE_CONFLICT")
                        payment.cancel_requested, payment.cancel_reason = True, "user"
                        now = await self._db._clock(session)
                        payment.next_attempt_at = payment.updated_at = now
                    await session.flush()
                    result = await self._db._order_view(session, checkout)
                elif payment is not None:
                    await self._cancel_paid(session, checkout, payment, order, who, trace_id,
                                            provider_key, refund_notify_url)
                    result = await self._db._order_view(session, checkout)
                else:
                    raise PurchaseError("ORDER_STATE_CONFLICT")
            result = result.model_copy(update={"cancellation_requested": True})
            await self._db._save_receipt(session, who, request_id, fingerprint, "cancel", result)
            return result

    @_safe
    async def reconcile_cancellations(
        self, provider_key: str, refund_notify_url: str | None = None,
    ) -> int:
        """Bounded admission of payments settling after a *new* accepted cancellation.

        No channel I/O here. Legacy QR close flags alone never opt into this policy.
        The serial worker rotates its bounded scan past blocked rows and wraps for retries.
        """
        async with self._db._transaction() as session:
            query = select(
                PaymentRow.tenant_id, PaymentRow.order_id,
                PaymentRow.customer_id, PaymentRow.actor_subject,
            ).join(PurchaseReceiptRow, (
                (PurchaseReceiptRow.tenant_id == PaymentRow.tenant_id)
                & (PurchaseReceiptRow.customer_id == PaymentRow.customer_id)
                & (PurchaseReceiptRow.actor_subject == PaymentRow.actor_subject)
                & (PurchaseReceiptRow.kind == "cancel")
                & (PurchaseReceiptRow.result["order_id"].astext
                   == cast(PaymentRow.order_id, String))
            )).join(OrderRow, (
                (OrderRow.tenant_id == PaymentRow.tenant_id)
                & (OrderRow.id == PaymentRow.order_id)
            )).where(
                PaymentRow.provider_key == provider_key,
                PaymentRow.state == "paid", PaymentRow.cancel_requested.is_(True),
                OrderRow.status.in_(("paid", "processing")),
            ).distinct().order_by(PaymentRow.tenant_id, PaymentRow.order_id).limit(20)
            cursor = self._cancellation_cursors.get(provider_key)
            candidates = (await session.execute(query.where(
                tuple_(PaymentRow.tenant_id, PaymentRow.order_id) > cursor,
            ) if cursor is not None else query)).all()
            if not candidates and cursor is not None:
                candidates = (await session.execute(query)).all()
        if candidates:
            self._cancellation_cursors[provider_key] = (
                candidates[-1].tenant_id, candidates[-1].order_id,
            )
        else:
            self._cancellation_cursors.pop(provider_key, None)
        admitted = 0
        for tenant, order_id, customer, subject in candidates:
            who = PurchaseScope(tenant, customer, subject)
            try:
                async with self._db._transaction() as session:
                    await self._db._customer(session, who)
                    await self._admission(session, who)
                    checkout = await self._checkout(session, who, order_id, False)
                    payment = await self._payment(session, tenant, order_id)
                    order = await session.get(OrderRow, (tenant, order_id), with_for_update=True)
                    if (
                        order is None or order.status not in ("paid", "processing")
                        or not payment.cancel_requested
                        or not await self._db._cancellation_requested(session, checkout)
                    ):
                        continue
                    await self._cancel_paid(session, checkout, payment, order, who, uuid4(),
                                            provider_key, refund_notify_url)
                    admitted += 1
            except (PurchaseError, RefundError):
                # Invalid records remain visible for review; they cannot start a refund.
                continue
        return admitted

    async def _restore(
        self, session: AsyncSession, case: AfterSaleRow, who: PurchaseScope, trace_id: UUID
    ) -> None:
        if case.restocked:
            raise PurchaseError("ORDER_STATE_CONFLICT")
        reserved = (
            await session.scalars(
                select(StockReservationRow)
                .where(
                    StockReservationRow.tenant_id == case.tenant_id,
                    StockReservationRow.order_id == case.order_id,
                )
                .order_by(StockReservationRow.product_id)
            )
        ).all()
        lines = {UUID(str(i["product_id"])): i["quantity"] for i in case.items}
        if {r.product_id: r.quantity for r in reserved} != lines:
            raise PurchaseError("ORDER_STATE_CONFLICT")
        for reservation in reserved:
            inventory = await session.get(
                InventoryRow, (case.tenant_id, reservation.product_id), with_for_update=True
            )
            if inventory is None or inventory.on_hand + reservation.quantity > 1_000_000_000:
                raise PurchaseError("STOCK_CHANGED")
            await self._db._event(
                session,
                who,
                inventory,
                trace_id,
                "return",
                reservation.quantity,
                0,
                order_no=case.order_no,
            )
        case.restocked = True

    async def _queue(
        self,
        session: AsyncSession,
        case: AfterSaleRow,
        payment: PaymentRow,
        order: OrderRow,
        who: PurchaseScope,
        restock: bool,
        trace_id: UUID,
        refund_notify_url: str | None = None,
    ) -> None:
        if restock:
            await self._restore(session, case, who, trace_id)
        now = await self._db._clock(session)
        assert payment.transaction_id is not None
        session.add(
            RefundRow(
                tenant_id=case.tenant_id,
                id=uuid4(),
                case_id=case.id,
                order_id=case.order_id,
                payment_id=payment.id,
                provider_key=payment.provider_key,
                transaction_id=payment.transaction_id,
                total_minor=payment.amount_minor,
                refund_minor=case.amount_minor,
                currency=case.currency,
                notify_url=refund_notify_url,
                approver_customer_id=who.customer_id,
                approver_subject=who.subject,
                state="queued",
                attempts=0,
                failures=0,
                next_attempt_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        case.status, order.status = "refund_queued", "refund_pending"

    @_safe
    async def action(
        self,
        who: PurchaseScope,
        case_id: UUID,
        body: AfterSaleAction,
        trace_id: UUID,
        provider_key: str | None,
        merchant: bool = False,
        refund_notify_url: str | None = None,
    ) -> AfterSaleReceipt:
        body = AfterSaleAction.model_validate(body.model_dump(exclude_unset=True))
        fingerprint = _digest(["action", str(case_id), merchant, body.model_dump(mode="json")])
        async with self._db._transaction() as session:
            await self._auth(session, who, merchant)
            await self._admission(session, who)
            old = await self._old(session, who, body.client_request_id, fingerprint, merchant)
            if old is not None:
                return old
            if merchant != (body.action in ("approve", "reject", "accept_return", "resume_refund")):
                raise PurchaseError("PURCHASE_FORBIDDEN")
            order_id = await self._identity(session, who, case_id, merchant)
            checkout = await self._checkout(session, who, order_id, merchant)
            payment = await self._payment(session, who.tenant_id, order_id)
            case = await self._case(session, who, case_id, merchant)
            refund = await self._refund(session, case)
            order = await session.get(OrderRow, (who.tenant_id, order_id), with_for_update=True)
            if order is None or case.version != body.expected_version:
                raise PurchaseError("PURCHASE_CONFLICT")
            count = await session.scalar(
                select(func.count())
                .select_from(AfterSaleEventRow)
                .where(
                    AfterSaleEventRow.tenant_id == who.tenant_id,
                    AfterSaleEventRow.case_id == case_id,
                    AfterSaleEventRow.actor_role != "system",
                )
            )
            if (count or 0) >= 100:
                raise PurchaseError("PURCHASE_CAPACITY")
            if body.action in ("approve", "accept_return", "resume_refund"):
                self._consistent(checkout, payment, order, provider_key, case)
                expected_states = (
                    ("refund_pending",)
                    if body.action == "resume_refund"
                    else ("shipped", "delivered")
                    if case.return_required
                    else ("paid", "processing")
                )
                if order.status not in expected_states:
                    raise PurchaseError("ORDER_STATE_CONFLICT")
            if body.action == "approve" and case.status == "requested":
                if case.return_required:
                    if body.return_instructions is None:
                        raise PurchaseError("INVALID_PURCHASE")
                    case.return_instructions = body.return_instructions
                    case.status = "return_required"
                else:
                    if body.return_instructions is not None:
                        raise PurchaseError("INVALID_PURCHASE")
                    await self._queue(
                        session, case, payment, order, who, True, trace_id, refund_notify_url
                    )
            elif body.action == "reject" and case.status == "requested":
                case.status = "rejected"
            elif body.action == "withdraw" and case.status in ("requested", "return_required"):
                case.status = "withdrawn"
            elif body.action == "ship_return" and case.status == "return_required":
                case.status, case.carrier, case.tracking_no = (
                    "return_in_transit",
                    body.carrier,
                    body.tracking_no,
                )
            elif body.action == "accept_return" and case.status == "return_in_transit":
                await self._queue(
                    session,
                    case,
                    payment,
                    order,
                    who,
                    body.restock is True,
                    trace_id,
                    refund_notify_url,
                )
            elif (
                body.action == "resume_refund"
                and case.status == "review"
                and refund is not None
                and refund.state == "review"
            ):
                now = await self._db._clock(session)
                refund.state, case.status = "queued", "refund_queued"
                refund.approver_customer_id, refund.approver_subject = who.customer_id, who.subject
                refund.failures, refund.failure_code = 0, None
                refund.lease = refund.lease_until = None
                refund.next_attempt_at = refund.updated_at = now
            else:
                raise PurchaseError("ORDER_STATE_CONFLICT")
            if merchant:
                case.merchant_note = body.note
            case.version += 1
            case.updated_at = await self._db._clock(session)
            await session.flush()
            await self._event(
                session,
                case,
                who,
                body.action,
                "merchant" if merchant else "customer",
                body.note,
                trace_id,
            )
            return await self._save(
                session, case, who, body.client_request_id, fingerprint, body.action, merchant
            )

    async def _authorized(self, session: AsyncSession, who: PurchaseScope) -> bool:
        try:
            await self._db._merchant(session, who, manager=True)
        except PurchaseError as error:
            if error.code != "PURCHASE_FORBIDDEN":
                raise
            return False
        return True

    async def _cancellation_authorized(
        self, session: AsyncSession, who: PurchaseScope, checkout: CheckoutRow, case: AfterSaleRow,
    ) -> bool:
        return (
            case.cancelled_before_dispatch
            and not case.return_required
            and case.restocked
            and who.tenant_id == case.tenant_id == checkout.tenant_id
            and who.customer_id == case.customer_id == checkout.customer_id
            and who.subject == case.actor_subject == checkout.actor_subject
            and await self._db._cancellation_requested(session, checkout)
        )

    def _command(self, row: RefundRow) -> RefundCommand:
        return RefundCommand(
            row.id,
            row.payment_id,
            row.transaction_id,
            row.total_minor,
            row.refund_minor,
            row.currency,
            row.notify_url,
        )

    async def _review(
        self, session: AsyncSession, case: AfterSaleRow, refund: RefundRow, code: RefundFailure
    ) -> None:
        refund.state, case.status, refund.failure_code = "review", "review", code
        refund.lease = refund.lease_until = None
        refund.updated_at = case.updated_at = await self._db._clock(session)
        case.version += 1
        await self._event(
            session,
            case,
            PurchaseScope(case.tenant_id, refund.approver_customer_id, refund.approver_subject),
            "refund_review",
            "system",
            None,
            refund.id,
        )

    async def _bound(
        self,
        session: AsyncSession,
        checkout: CheckoutRow,
        payment: PaymentRow,
        case: AfterSaleRow,
        refund: RefundRow,
        *,
        allow_review: bool = False,
    ) -> OrderRow | None:
        order = await session.get(OrderRow, (case.tenant_id, case.order_id), with_for_update=True)
        if case.cancelled_before_dispatch:
            if (
                case.return_required or not case.restocked
                or not await self._db._cancellation_requested(session, checkout)
            ):
                return None
            try:
                await self._unshipped(session, checkout)
            except PurchaseError:
                return None
        try:
            self._consistent(checkout, payment, order, refund.provider_key, case)
        except (PurchaseError, RefundError):
            return None
        if (
            order is None
            or order.status != "refund_pending"
            or case.status
            not in (
                ("refund_queued", "refund_processing", "review")
                if allow_review
                else ("refund_queued", "refund_processing")
            )
            or refund.payment_id != payment.id
            or refund.order_id != order.id
            or refund.total_minor != payment.amount_minor
            or refund.refund_minor != case.amount_minor
            or refund.transaction_id != payment.transaction_id
            or refund.currency != payment.currency
        ):
            return None
        return order

    @_safe
    async def claim(self, provider_key: str) -> RefundWork | None:
        async with self._db._transaction() as session:
            now = await self._db._clock(session)
            candidates = (
                await session.execute(
                    select(
                        RefundRow.tenant_id,
                        RefundRow.id,
                        RefundRow.case_id,
                        RefundRow.order_id,
                        RefundRow.payment_id,
                        RefundRow.approver_customer_id,
                        RefundRow.approver_subject,
                        RefundRow.submitted_at,
                    )
                    .where(
                        RefundRow.provider_key == provider_key,
                        RefundRow.state.in_(("queued", "processing")),
                        RefundRow.next_attempt_at <= now,
                        (RefundRow.lease_until.is_(None) | (RefundRow.lease_until <= now)),
                    )
                    .order_by(RefundRow.next_attempt_at, RefundRow.id)
                    .limit(20)
                )
            ).all()
            for (
                tenant,
                refund_id,
                case_id,
                order_id,
                payment_id,
                customer,
                subject,
                submitted,
            ) in candidates:
                who = PurchaseScope(tenant, customer, subject)
                authorized = submitted is not None or await self._authorized(session, who)
                checkout = await session.get(
                    CheckoutRow, (tenant, order_id), with_for_update={"skip_locked": True}
                )
                if checkout is None:
                    continue
                payment = await session.get(
                    PaymentRow, (tenant, payment_id), with_for_update={"skip_locked": True}
                )
                case = await session.get(
                    AfterSaleRow, (tenant, case_id), with_for_update={"skip_locked": True}
                )
                refund = await session.get(
                    RefundRow, (tenant, refund_id), with_for_update={"skip_locked": True}
                )
                now = await self._db._clock(session)
                if (
                    payment is None
                    or case is None
                    or refund is None
                    or refund.state not in ("queued", "processing")
                    or refund.provider_key != provider_key
                    or refund.next_attempt_at > now
                    or (refund.lease_until is not None and refund.lease_until > now)
                ):
                    continue
                authorized = authorized or await self._cancellation_authorized(
                    session, who, checkout, case
                )
                if (not authorized and refund.submitted_at is None) or await self._bound(
                    session, checkout, payment, case, refund
                ) is None:
                    await self._review(session, case, refund, "REFUND_REVIEW_REQUIRED")
                    continue
                # A crashed lease is an unknown attempt; bound repeated crashes too.
                if refund.lease is not None:
                    refund.failures += 1
                if refund.failures >= 3:
                    await self._review(session, case, refund, "REFUND_UNAVAILABLE")
                    continue
                lease = uuid4()
                refund.lease, refund.lease_until = lease, now + timedelta(seconds=45)
                refund.attempts += 1
                await session.flush()
                return RefundWork(
                    self._command(refund),
                    tenant,
                    order_id,
                    case_id,
                    lease,
                    refund.submitted_at is not None,
                    who,
                )
            return None

    async def _current(
        self, session: AsyncSession, work: RefundWork
    ) -> tuple[CheckoutRow, PaymentRow, AfterSaleRow, RefundRow, bool] | None:
        checkout = await session.get(
            CheckoutRow, (work.tenant_id, work.order_id), with_for_update=True
        )
        payment = await session.get(
            PaymentRow, (work.tenant_id, work.command.payment_id), with_for_update=True
        )
        case = await session.get(AfterSaleRow, (work.tenant_id, work.case_id), with_for_update=True)
        refund = await session.get(
            RefundRow, (work.tenant_id, work.command.refund_id), with_for_update=True
        )
        now = await self._db._clock(session)
        if (
            checkout is None
            or payment is None
            or case is None
            or refund is None
            or refund.state not in ("queued", "processing")
            or refund.lease != work.lease
            or refund.lease_until is None
            or refund.lease_until <= now
            or refund.case_id != case.id
            or refund.order_id != work.order_id
            or self._command(refund) != work.command
            or refund.approver_customer_id != work.actor.customer_id
            or refund.approver_subject != work.actor.subject
            or work.actor.tenant_id != work.tenant_id
        ):
            return None
        authorized = (
            refund.submitted_at is not None
            or await self._cancellation_authorized(session, work.actor, checkout, case)
            or await self._authorized(session, work.actor)
        )
        order = await self._bound(session, checkout, payment, case, refund)
        if refund.lease_until <= await self._db._clock(session):
            return None
        if (not authorized and refund.submitted_at is None) or order is None:
            await self._review(session, case, refund, "REFUND_REVIEW_REQUIRED")
            return None
        return checkout, payment, case, refund, authorized

    @_safe
    async def mark_submitted(self, work: RefundWork) -> bool:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return False
            refund = current[3]
            now = await self._db._clock(session)
            if refund.lease_until is None or refund.lease_until <= now:
                return False
            refund.submitted_at = refund.submitted_at or now
            await session.flush()
            return True

    @_safe
    async def apply(self, work: RefundWork, snapshot: RefundSnapshot) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            checkout, payment, case, refund, _ = current
            await self._apply_result(session, checkout, payment, case, refund, work.actor, snapshot)

    async def _apply_result(
        self,
        session: AsyncSession,
        checkout: CheckoutRow,
        payment: PaymentRow,
        case: AfterSaleRow,
        refund: RefundRow,
        actor: PurchaseScope,
        snapshot: RefundSnapshot,
        *,
        allow_review: bool = False,
    ) -> None:
        """Caller holds checkout, payment, case and refund locks in that order."""
        if refund.state == "succeeded":
            return
        command = self._command(refund)
        if (
            snapshot.refund_no != command.refund_no
            or snapshot.trade_no != command.trade_no
            or snapshot.total_minor != command.total_minor
            or type(snapshot.total_minor) is not int
            or snapshot.refund_minor != command.refund_minor
            or type(snapshot.refund_minor) is not int
            or snapshot.currency != command.currency
            or snapshot.transaction_id != command.transaction_id
            or not snapshot.channel_refund_id
            or len(snapshot.channel_refund_id) > 80
            or refund.submitted_at is None
            or (
                refund.channel_refund_id is not None
                and refund.channel_refund_id != snapshot.channel_refund_id
            )
        ):
            await self._review(session, case, refund, "REFUND_VERIFICATION_FAILED")
            return
        if snapshot.state not in ("processing", "succeeded"):
            await self._review(session, case, refund, "REFUND_REVIEW_REQUIRED")
            return
        if allow_review and refund.state == "review" and snapshot.state == "processing":
            return
        order = await self._bound(
            session, checkout, payment, case, refund, allow_review=allow_review
        )
        now = await self._db._clock(session)
        if order is None or (
            not allow_review and (refund.lease_until is None or refund.lease_until <= now)
        ):
            return
        refund.channel_refund_id, refund.failure_code, refund.failures = (
            snapshot.channel_refund_id,
            None,
            0,
        )
        if snapshot.accepted_at is not None and refund.channel_accepted_at is None:
            refund.channel_accepted_at = snapshot.accepted_at
        refund.lease = refund.lease_until = None
        old_state = refund.state
        refund.state = "succeeded" if snapshot.state == "succeeded" else "processing"
        case.status = "refunded" if snapshot.state == "succeeded" else "refund_processing"
        if snapshot.state == "succeeded":
            order.status = "refunded"
        else:
            elapsed = (now - refund.created_at).total_seconds()
            interval = 60 if elapsed < 300 else min(1800, 60 * (2 ** min(5, int(elapsed // 300))))
            refund.next_attempt_at = now + timedelta(seconds=interval)
        refund.updated_at = case.updated_at = now
        if old_state != refund.state:
            case.version += 1
            await self._event(
                session,
                case,
                actor,
                "refund_succeeded" if snapshot.state == "succeeded" else "refund_processing",
                "system",
                None,
                refund.id,
            )
        await session.flush()

    @_safe
    async def fail(self, work: RefundWork, code: RefundFailure) -> None:
        async with self._db._transaction() as session:
            current = await self._current(session, work)
            if current is None:
                return
            case, refund = current[2], current[3]
            refund.failures += 1
            if code != "REFUND_UNAVAILABLE" or refund.failures >= 3:
                await self._review(session, case, refund, code)
            else:
                refund.failure_code = code
                refund.lease = refund.lease_until = None
                refund.updated_at = case.updated_at = await self._db._clock(session)
                refund.next_attempt_at = refund.updated_at + timedelta(seconds=60)
                case.version += 1
            await session.flush()
