"""Scoped carts and stock reservations commit with order snapshots in PostgreSQL."""

import hashlib
import hmac
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy import String, and_, case, delete, func, or_, select, text, tuple_
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.purchasing import (
    CartChange,
    CartLine,
    CartView,
    CheckoutInput,
    ClosedOrderPreview,
    ClosedOrdersCleared,
    InventoryAdjustment,
    InventoryEvent,
    InventoryView,
    OrderAfterSale,
    PurchaseError,
    PurchaseLine,
    PurchaseOrder,
    PurchaseOrderPage,
    PurchaseScope,
)
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    CustomerRow,
    OrderItemRow,
    OrderRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    CustomerHiddenOrderRow,
    InventoryEventRow,
    InventoryRow,
    PurchaseCartItemRow,
    PurchaseCartRow,
    PurchaseReceiptRow,
    StockReservationRow,
)
from ecommerce_agent.modules.catalog.management import ProductImageReference

_IMAGES = TypeAdapter(tuple[ProductImageReference, ...])


def _safe[**P, T](operation: Callable[P, Awaitable[T]]) -> Callable[P, Coroutine[Any, Any, T]]:
    @wraps(operation)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await operation(*args, **kwargs)
        except (SQLAlchemyError, ValidationError, OSError):
            pass
        raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")

    return wrapped


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _stock(row: InventoryRow) -> InventoryView:
    return InventoryView(
        product_id=row.product_id,
        on_hand=row.on_hand,
        reserved=row.reserved,
        available=row.on_hand - row.reserved,
        version=row.version,
    )


class PostgresPurchasingRepository:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        async with self._factory.begin() as session:
            await session.execute(text("SET LOCAL lock_timeout = '3s'"))
            await session.execute(text("SET LOCAL statement_timeout = '5s'"))
            yield session

    async def _clock(self, session: AsyncSession) -> datetime:
        return cast(datetime, await session.scalar(select(func.clock_timestamp())))

    async def _customer(self, session: AsyncSession, scope: PurchaseScope) -> None:
        if (
            not scope.subject
            or len(scope.subject) > 256
            or await session.get(
                CustomerRow, (scope.tenant_id, scope.customer_id), with_for_update={"read": True}
            )
            is None
        ):
            raise PurchaseError("PURCHASE_FORBIDDEN")

    async def _merchant(
        self, session: AsyncSession, scope: PurchaseScope, *, manager: bool = False
    ) -> None:
        await self._customer(session, scope)
        membership = await session.get(
            CatalogMembershipRow,
            (scope.tenant_id, scope.customer_id, scope.subject),
            with_for_update={"read": True},
        )
        if (
            membership is None
            or not membership.is_active
            or (manager and membership.role != "catalog_manager")
        ):
            raise PurchaseError("PURCHASE_FORBIDDEN")

    async def _owner_lock(self, session: AsyncSession, scope: PurchaseScope) -> None:
        await self._customer(session, scope)
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {
                "key": "purchase:"
                + _digest([str(scope.tenant_id), str(scope.customer_id), scope.subject])
            },
        )

    async def _product(
        self, session: AsyncSession, scope: PurchaseScope, product_id: UUID, *, buy: bool = False
    ) -> ProductRow:
        product = await session.get(
            ProductRow, (scope.tenant_id, product_id), with_for_update={"read": True}
        )
        if product is None:
            raise PurchaseError("PURCHASE_NOT_FOUND")
        if buy and (not product.is_active or product.archived_at is not None):
            raise PurchaseError("PRODUCT_UNAVAILABLE")
        return product

    async def _inventory(
        self, session: AsyncSession, scope: PurchaseScope, product_id: UUID
    ) -> InventoryRow:
        await session.execute(
            insert(InventoryRow)
            .values(
                tenant_id=scope.tenant_id, product_id=product_id, on_hand=0, reserved=0, version=0
            )
            .on_conflict_do_nothing()
        )
        row = await session.get(InventoryRow, (scope.tenant_id, product_id), with_for_update=True)
        assert row is not None
        return row

    async def _receipt(
        self, session: AsyncSession, scope: PurchaseScope, request_id: UUID, fingerprint: str
    ) -> dict[str, object] | None:
        old = await session.get(
            PurchaseReceiptRow, (scope.tenant_id, scope.customer_id, scope.subject, request_id)
        )
        if old is not None:
            if old.fingerprint != fingerprint:
                raise PurchaseError("PURCHASE_CONFLICT")
            return old.result
        count = await session.scalar(
            select(func.count())
            .select_from(PurchaseReceiptRow)
            .where(
                PurchaseReceiptRow.tenant_id == scope.tenant_id,
                PurchaseReceiptRow.customer_id == scope.customer_id,
                PurchaseReceiptRow.actor_subject == scope.subject,
            )
        )
        if (count or 0) >= 10000:
            raise PurchaseError("PURCHASE_CAPACITY")
        return None

    async def _save_receipt(
        self,
        session: AsyncSession,
        scope: PurchaseScope,
        request_id: UUID,
        fingerprint: str,
        kind: str,
        result: BaseModel,
    ) -> None:
        session.add(
            PurchaseReceiptRow(
                tenant_id=scope.tenant_id,
                customer_id=scope.customer_id,
                actor_subject=scope.subject,
                request_id=request_id,
                fingerprint=fingerprint,
                kind=kind,
                # The live aftersale reference is not part of an immutable purchase receipt.
                # Keep receipt JSON readable by the preceding application version.
                result=result.model_dump(
                    mode="json",
                    exclude=(
                        {"aftersale", "hidden_from_customer", "cancellation_requested"}
                        if isinstance(result, PurchaseOrder) else set()
                    ),
                ),
                created_at=await self._clock(session),
            )
        )
        await session.flush()

    async def _event(
        self,
        session: AsyncSession,
        scope: PurchaseScope,
        row: InventoryRow,
        trace_id: UUID,
        operation: str,
        on_hand: int,
        reserved: int,
        *,
        reason: str | None = None,
        order_no: str | None = None,
    ) -> None:
        row.on_hand += on_hand
        row.reserved += reserved
        row.version += 1
        session.add(
            InventoryEventRow(
                tenant_id=scope.tenant_id,
                id=uuid4(),
                product_id=row.product_id,
                customer_id=scope.customer_id,
                actor_subject=scope.subject,
                trace_id=trace_id,
                operation=operation,
                order_no=order_no,
                delta_on_hand=on_hand,
                delta_reserved=reserved,
                on_hand=row.on_hand,
                reserved=row.reserved,
                version=row.version,
                reason=reason,
                occurred_at=await self._clock(session),
            )
        )

    @_safe
    async def inventory(self, scope: PurchaseScope, product_id: UUID) -> InventoryView:
        async with self._transaction() as session:
            await self._merchant(session, scope)
            await self._product(session, scope, product_id)
            row = await session.get(InventoryRow, (scope.tenant_id, product_id))
            return (
                _stock(row)
                if row
                else InventoryView(
                    product_id=product_id, on_hand=0, reserved=0, available=0, version=0
                )
            )

    @_safe
    async def adjust(
        self, scope: PurchaseScope, product_id: UUID, input: InventoryAdjustment, trace_id: UUID
    ) -> InventoryView:
        input = InventoryAdjustment.model_validate(input.model_dump())
        fingerprint = _digest(["inventory", str(product_id), input.model_dump(mode="json")])
        async with self._transaction() as session:
            await self._merchant(session, scope, manager=True)
            await self._owner_lock(session, scope)
            old = await self._receipt(session, scope, input.client_request_id, fingerprint)
            if old is not None:
                return InventoryView.model_validate(old)
            product = await self._product(session, scope, product_id)
            if product.archived_at is not None:
                raise PurchaseError("PRODUCT_UNAVAILABLE")
            row = await self._inventory(session, scope, product_id)
            if row.version != input.expected_version:
                raise PurchaseError("STOCK_CHANGED")
            if not row.reserved <= row.on_hand + input.delta <= 1_000_000_000:
                raise PurchaseError("STOCK_INSUFFICIENT")
            await self._event(
                session, scope, row, trace_id, "adjust", input.delta, 0, reason=input.reason
            )
            result = _stock(row)
            await self._save_receipt(
                session, scope, input.client_request_id, fingerprint, "inventory", result
            )
            return result

    @_safe
    async def inventory_events(
        self, scope: PurchaseScope, product_id: UUID
    ) -> tuple[InventoryEvent, ...]:
        async with self._transaction() as session:
            await self._merchant(session, scope)
            await self._product(session, scope, product_id)
            rows = (
                await session.scalars(
                    select(InventoryEventRow)
                    .where(
                        InventoryEventRow.tenant_id == scope.tenant_id,
                        InventoryEventRow.product_id == product_id,
                    )
                    .order_by(InventoryEventRow.version.desc())
                    .limit(20)
                )
            ).all()
            return tuple(
                InventoryEvent(
                    event_id=row.id,
                    product_id=row.product_id,
                    operation=cast(
                        Literal["adjust", "reserve", "release", "consume", "return"], row.operation
                    ),
                    order_no=row.order_no,
                    delta_on_hand=row.delta_on_hand,
                    delta_reserved=row.delta_reserved,
                    on_hand=row.on_hand,
                    reserved=row.reserved,
                    version=row.version,
                    reason=row.reason,
                    occurred_at=row.occurred_at,
                )
                for row in rows
            )

    async def _cart_row(self, session: AsyncSession, scope: PurchaseScope) -> PurchaseCartRow:
        await session.execute(
            insert(PurchaseCartRow)
            .values(
                tenant_id=scope.tenant_id,
                customer_id=scope.customer_id,
                actor_subject=scope.subject,
                version=0,
            )
            .on_conflict_do_nothing()
        )
        row = await session.get(
            PurchaseCartRow,
            (scope.tenant_id, scope.customer_id, scope.subject),
            with_for_update=True,
        )
        assert row is not None
        return row

    async def _cart_items(
        self, session: AsyncSession, scope: PurchaseScope
    ) -> list[PurchaseCartItemRow]:
        return list(
            (
                await session.scalars(
                    select(PurchaseCartItemRow)
                    .where(
                        PurchaseCartItemRow.tenant_id == scope.tenant_id,
                        PurchaseCartItemRow.customer_id == scope.customer_id,
                        PurchaseCartItemRow.actor_subject == scope.subject,
                    )
                    .order_by(PurchaseCartItemRow.product_id)
                )
            ).all()
        )

    async def _line_images(
        self,
        session: AsyncSession,
        tenant: UUID,
        product_ids: Iterable[UUID],
    ) -> dict[UUID, tuple[ProductImageReference, ...]]:
        ids = set(product_ids)
        if not ids:
            return {}
        rows = (
            await session.execute(
                select(ProductRow.id, ProductRow.images).where(
                    ProductRow.tenant_id == tenant,
                    ProductRow.id.in_(ids),
                    ProductRow.is_active.is_(True),
                    ProductRow.archived_at.is_(None),
                )
            )
        ).all()
        return {row.id: _IMAGES.validate_python(row.images)[:1] for row in rows}

    async def _cart_view(
        self, session: AsyncSession, scope: PurchaseScope, version: int
    ) -> CartView:
        rows = (
            await session.execute(
                select(PurchaseCartItemRow, ProductRow, InventoryRow)
                .join(
                    ProductRow,
                    (ProductRow.tenant_id == PurchaseCartItemRow.tenant_id)
                    & (ProductRow.id == PurchaseCartItemRow.product_id),
                )
                .outerjoin(
                    InventoryRow,
                    (InventoryRow.tenant_id == ProductRow.tenant_id)
                    & (InventoryRow.product_id == ProductRow.id),
                )
                .where(
                    PurchaseCartItemRow.tenant_id == scope.tenant_id,
                    PurchaseCartItemRow.customer_id == scope.customer_id,
                    PurchaseCartItemRow.actor_subject == scope.subject,
                )
                .order_by(PurchaseCartItemRow.product_id)
            )
        ).all()
        items = tuple(
            CartLine(
                product_id=product.id,
                sku=product.sku,
                name=product.name,
                quantity=line.quantity,
                unit_price_minor=product.price_minor,
                currency=product.currency,
                line_total_minor=product.price_minor * line.quantity,
                available_quantity=max(0, stock.on_hand - stock.reserved) if stock else 0,
                purchasable=product.is_active and product.archived_at is None,
                images=_IMAGES.validate_python(product.images)[:1]
                if product.is_active and product.archived_at is None
                else (),
            )
            for line, product, stock in rows
        )
        currencies = {item.currency for item in items}
        total = sum(item.line_total_minor for item in items)
        currency = next(iter(currencies)) if len(currencies) == 1 else None
        quote = _digest(
            {
                "version": version,
                "items": [
                    item.model_dump(mode="json", exclude={"available_quantity", "images"})
                    for item in items
                ],
            }
        )
        return CartView(
            version=version,
            items=items,
            currency=currency,
            total_amount_minor=total
            if len(currencies) <= 1 and total <= 9_000_000_000_000
            else None,
            quote_digest=quote,
        )

    @_safe
    async def cart(self, scope: PurchaseScope) -> CartView:
        async with self._transaction() as session:
            # The owner lock also protects a cart whose header does not exist yet.
            await self._owner_lock(session, scope)
            row = await session.get(
                PurchaseCartRow,
                (scope.tenant_id, scope.customer_id, scope.subject),
                with_for_update={"read": True},
            )
            return await self._cart_view(session, scope, row.version if row else 0)

    @_safe
    async def change_cart(
        self, scope: PurchaseScope, input: CartChange, trace_id: UUID
    ) -> CartView:
        del trace_id
        async with self._transaction() as session:
            await self._owner_lock(session, scope)
            return await self.change_cart_locked(session, scope, input)

    async def change_cart_locked(
        self,
        session: AsyncSession,
        scope: PurchaseScope,
        input: CartChange,
    ) -> CartView:
        """Apply within the caller transaction after acquiring the purchase owner lock."""
        input = CartChange.model_validate(input.model_dump())
        fingerprint = _digest(["cart", input.model_dump(mode="json")])
        old = await self._receipt(session, scope, input.client_request_id, fingerprint)
        if old is not None:
            return CartView.model_validate(old)
        cart = await self._cart_row(session, scope)
        if cart.version != input.expected_version:
            raise PurchaseError("CART_CHANGED")
        if input.quantity:
            await self._product(session, scope, input.product_id, buy=True)
        key = (scope.tenant_id, scope.customer_id, scope.subject, input.product_id)
        item = await session.get(PurchaseCartItemRow, key)
        if not input.quantity:
            if item is not None:
                await session.delete(item)
        elif item is not None:
            item.quantity = input.quantity
        else:
            if len(await self._cart_items(session, scope)) >= 50:
                raise PurchaseError("PURCHASE_CAPACITY")
            session.add(
                PurchaseCartItemRow(
                    tenant_id=scope.tenant_id,
                    customer_id=scope.customer_id,
                    actor_subject=scope.subject,
                    product_id=input.product_id,
                    quantity=input.quantity,
                )
            )
        cart.version += 1
        await session.flush()
        result = await self._cart_view(session, scope, cart.version)
        await self._save_receipt(
            session, scope, input.client_request_id, fingerprint, "cart", result
        )
        return result

    async def _order_aftersales(
        self, session: AsyncSession, checkouts: Iterable[CheckoutRow]
    ) -> dict[UUID, OrderAfterSale]:
        owners = [
            (row.tenant_id, row.order_id, row.customer_id, row.actor_subject) for row in checkouts
        ]
        if not owners:
            return {}
        rows = (
            await session.execute(
                select(
                    AfterSaleRow.order_id,
                    AfterSaleRow.id.label("case_id"),
                    AfterSaleRow.status,
                    AfterSaleRow.version,
                    AfterSaleRow.created_at,
                    AfterSaleRow.cancelled_before_dispatch,
                )
                .where(
                    tuple_(
                        AfterSaleRow.tenant_id,
                        AfterSaleRow.order_id,
                        AfterSaleRow.customer_id,
                        AfterSaleRow.actor_subject,
                    ).in_(owners)
                )
                .distinct(AfterSaleRow.order_id)
                .order_by(
                    AfterSaleRow.order_id, AfterSaleRow.created_at.desc(), AfterSaleRow.id.desc()
                )
            )
        ).mappings()
        return {
            row["order_id"]: OrderAfterSale.model_validate(
                {key: row[key] for key in (
                    "case_id", "status", "version", "created_at", "cancelled_before_dispatch"
                )}
            )
            for row in rows
        }

    async def _order_view(
        self,
        session: AsyncSession,
        row: CheckoutRow,
        images: Mapping[UUID, tuple[ProductImageReference, ...]] | None = None,
        aftersales: Mapping[UUID, OrderAfterSale] | None = None,
        hidden_from_customer: bool | None = None,
    ) -> PurchaseOrder:
        # Select columns in one statement: a concurrent cancellation must not
        # combine an old checkout reason with a new order status.
        snapshot = (
            (
                await session.execute(
                    select(
                        OrderRow.id.label("order_id"),
                        OrderRow.order_no,
                        OrderRow.status,
                        OrderRow.currency,
                        OrderRow.total_amount_minor,
                        CheckoutRow.items,
                        CheckoutRow.shipping,
                        CheckoutRow.created_at,
                        CheckoutRow.expires_at,
                        CheckoutRow.cancelled_reason,
                    )
                    .join(
                        CheckoutRow,
                        (CheckoutRow.tenant_id == OrderRow.tenant_id)
                        & (CheckoutRow.order_id == OrderRow.id),
                    )
                    .where(
                        OrderRow.tenant_id == row.tenant_id,
                        OrderRow.id == row.order_id,
                    )
                )
            )
            .mappings()
            .one()
        )
        result = PurchaseOrder.model_validate(dict(snapshot))
        if aftersales is None:
            aftersales = await self._order_aftersales(session, [row])
        if hidden_from_customer is None:
            active_case = aftersales.get(row.order_id)
            hidden_from_customer = (
                (not active_case or active_case.status in {"refunded", "rejected", "withdrawn"})
                and await session.get(CustomerHiddenOrderRow, (
                    row.tenant_id, row.order_id, row.customer_id, row.actor_subject,
                )) is not None
            )
        if images is None:
            images = await self._line_images(
                session,
                row.tenant_id,
                (line.product_id for line in result.items),
            )
        return result.model_copy(
            update={
                "aftersale": aftersales.get(row.order_id),
                "cancellation_requested": await self._cancellation_requested(session, row),
                "hidden_from_customer": hidden_from_customer,
                "items": tuple(
                    line.model_copy(update={"images": images.get(line.product_id, ())})
                    for line in result.items
                ),
            }
        )

    async def _cancellation_requested(self, session: AsyncSession, row: CheckoutRow) -> bool:
        """Only this release's accepted receipts opt into automatic cancellation policy.

        Historical payment QR close requests must never become automatic refunds.
        """
        return bool(await session.scalar(select(PurchaseReceiptRow.request_id).where(
            PurchaseReceiptRow.tenant_id == row.tenant_id,
            PurchaseReceiptRow.customer_id == row.customer_id,
            PurchaseReceiptRow.actor_subject == row.actor_subject,
            PurchaseReceiptRow.kind == "cancel",
            PurchaseReceiptRow.result["order_id"].astext == str(row.order_id),
        ).limit(1)))

    async def _owned_order(
        self, session: AsyncSession, scope: PurchaseScope, order_id: UUID
    ) -> CheckoutRow:
        row = await session.get(CheckoutRow, (scope.tenant_id, order_id), with_for_update=True)
        if (
            row is None
            or row.customer_id != scope.customer_id
            or row.actor_subject != scope.subject
        ):
            raise PurchaseError("PURCHASE_NOT_FOUND")
        return row

    async def _checkout_payment(
        self,
        session: AsyncSession,
        scope: PurchaseScope,
        checkout: CheckoutRow,
        request_id: UUID,
    ) -> None:
        """Composition-specific enqueue hook inside a new checkout transaction."""

    @_safe
    async def checkout(
        self, scope: PurchaseScope, input: CheckoutInput, trace_id: UUID
    ) -> PurchaseOrder:
        input = CheckoutInput.model_validate(input.model_dump())
        fingerprint = _digest(["checkout", input.model_dump(mode="json")])
        async with self._transaction() as session:
            await self._owner_lock(session, scope)
            old = await self._receipt(session, scope, input.client_request_id, fingerprint)
            if old is not None:
                original = PurchaseOrder.model_validate(old)
                return await self._order_view(
                    session, await self._owned_order(session, scope, original.order_id)
                )
            cart = await self._cart_row(session, scope)
            if cart.version != input.cart_version:
                raise PurchaseError("CART_CHANGED")
            lines = await self._cart_items(session, scope)
            if not lines:
                raise PurchaseError("CART_EMPTY")
            for line in lines:
                await self._product(session, scope, line.product_id, buy=True)
            stocks = {
                line.product_id: await self._inventory(session, scope, line.product_id)
                for line in lines
            }
            quote = await self._cart_view(session, scope, cart.version)
            if not hmac.compare_digest(quote.quote_digest, input.quote_digest):
                raise PurchaseError("CHECKOUT_CHANGED")
            if quote.currency is None or quote.total_amount_minor is None:
                raise PurchaseError("INVALID_PURCHASE")
            if any(item.available_quantity < item.quantity for item in quote.items):
                raise PurchaseError("STOCK_INSUFFICIENT")
            pending = await session.scalar(
                select(func.count())
                .select_from(CheckoutRow)
                .where(
                    CheckoutRow.tenant_id == scope.tenant_id,
                    CheckoutRow.customer_id == scope.customer_id,
                    CheckoutRow.actor_subject == scope.subject,
                    CheckoutRow.reservation_status == "held",
                )
            )
            if (pending or 0) >= 20:
                raise PurchaseError("PURCHASE_CAPACITY")
            now, order_id = await self._clock(session), uuid4()
            order_no = "EC-" + order_id.hex.upper()
            session.add(
                OrderRow(
                    tenant_id=scope.tenant_id,
                    id=order_id,
                    customer_id=scope.customer_id,
                    order_no=order_no,
                    status="pending_payment",
                    created_at=now,
                    currency=quote.currency,
                    total_amount_minor=quote.total_amount_minor,
                )
            )
            await session.flush()
            items = [
                PurchaseLine.model_validate(
                    item.model_dump(exclude={"available_quantity", "purchasable", "images"})
                ).model_dump(mode="json", exclude={"images"})
                for item in quote.items
            ]
            checkout = CheckoutRow(
                tenant_id=scope.tenant_id,
                order_id=order_id,
                customer_id=scope.customer_id,
                actor_subject=scope.subject,
                trace_id=trace_id,
                shipping=input.shipping.model_dump(mode="json"),
                items=items,
                created_at=now,
                expires_at=now + timedelta(minutes=15),
                reservation_status="held",
            )
            session.add(checkout)
            await session.flush()
            for index, item in enumerate(quote.items, 1):
                session.add(
                    OrderItemRow(
                        tenant_id=scope.tenant_id,
                        order_id=order_id,
                        line_no=index,
                        sku_snapshot=item.sku,
                        product_name_snapshot=item.name,
                        quantity=item.quantity,
                        unit_price_minor=item.unit_price_minor,
                    )
                )
                session.add(
                    StockReservationRow(
                        tenant_id=scope.tenant_id,
                        order_id=order_id,
                        product_id=item.product_id,
                        quantity=item.quantity,
                    )
                )
                await self._event(
                    session,
                    scope,
                    stocks[item.product_id],
                    trace_id,
                    "reserve",
                    0,
                    item.quantity,
                    order_no=order_no,
                )
            await session.execute(
                delete(PurchaseCartItemRow).where(
                    PurchaseCartItemRow.tenant_id == scope.tenant_id,
                    PurchaseCartItemRow.customer_id == scope.customer_id,
                    PurchaseCartItemRow.actor_subject == scope.subject,
                )
            )
            cart.version += 1
            await self._checkout_payment(session, scope, checkout, input.client_request_id)
            result = await self._order_view(session, checkout)
            await self._save_receipt(
                session, scope, input.client_request_id, fingerprint, "checkout", result
            )
            return result

    async def _release(
        self,
        session: AsyncSession,
        row: CheckoutRow,
        reason: Literal["user", "expired"],
        trace_id: UUID,
        *,
        payment_verified: bool = False,
    ) -> None:
        order = await session.get(OrderRow, (row.tenant_id, row.order_id), with_for_update=True)
        assert order is not None
        if order.status == "cancelled" and row.reservation_status == "released":
            return
        if order.status != "pending_payment" or row.reservation_status != "held":
            raise PurchaseError("ORDER_STATE_CONFLICT")
        if not payment_verified and await self._has_payment(session, row):
            raise PurchaseError("PAYMENT_IN_PROGRESS")
        reservations = (
            await session.scalars(
                select(StockReservationRow)
                .where(
                    StockReservationRow.tenant_id == row.tenant_id,
                    StockReservationRow.order_id == row.order_id,
                )
                .order_by(StockReservationRow.product_id)
            )
        ).all()
        owner = PurchaseScope(row.tenant_id, row.customer_id, row.actor_subject)
        for reservation in reservations:
            stock = await session.get(
                InventoryRow, (row.tenant_id, reservation.product_id), with_for_update=True
            )
            if stock is None or stock.reserved < reservation.quantity:
                raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
            await self._event(
                session,
                owner,
                stock,
                trace_id,
                "release",
                0,
                -reservation.quantity,
                order_no=order.order_no,
            )
        order.status, row.reservation_status, row.cancelled_reason = "cancelled", "released", reason
        await session.flush()

    @_safe
    async def order(self, scope: PurchaseScope, order_id: UUID) -> PurchaseOrder:
        async with self._transaction() as session:
            await self._customer(session, scope)
            row = await self._owned_order(session, scope, order_id)
            if (
                row.reservation_status == "held"
                and row.expires_at <= await self._clock(session)
                and not await self._has_payment(session, row)
            ):
                await self._release(session, row, "expired", row.trace_id)
            return await self._order_view(session, row)

    @_safe
    async def orders(
        self, scope: PurchaseScope, cursor: str | UUID | None = None,
    ) -> PurchaseOrderPage:
        async with self._transaction() as session:
            await self._customer(session, scope)
            hidden = select(CustomerHiddenOrderRow.order_id).where(
                CustomerHiddenOrderRow.tenant_id == CheckoutRow.tenant_id,
                CustomerHiddenOrderRow.order_id == CheckoutRow.order_id,
                CustomerHiddenOrderRow.customer_id == CheckoutRow.customer_id,
                CustomerHiddenOrderRow.actor_subject == CheckoutRow.actor_subject,
            ).exists()
            active_case = select(AfterSaleRow.id).where(
                AfterSaleRow.tenant_id == CheckoutRow.tenant_id,
                AfterSaleRow.order_id == CheckoutRow.order_id,
                AfterSaleRow.customer_id == CheckoutRow.customer_id,
                AfterSaleRow.actor_subject == CheckoutRow.actor_subject,
                AfterSaleRow.status.not_in(("refunded", "rejected", "withdrawn")),
            ).exists()
            cancel_intent = select(PurchaseReceiptRow.request_id).where(
                PurchaseReceiptRow.tenant_id == CheckoutRow.tenant_id,
                PurchaseReceiptRow.customer_id == CheckoutRow.customer_id,
                PurchaseReceiptRow.actor_subject == CheckoutRow.actor_subject,
                PurchaseReceiptRow.kind == "cancel",
                PurchaseReceiptRow.result["order_id"].astext
                == sql_cast(CheckoutRow.order_id, String),
            ).exists()
            cancelled_case = select(AfterSaleRow.id).where(
                AfterSaleRow.tenant_id == CheckoutRow.tenant_id,
                AfterSaleRow.order_id == CheckoutRow.order_id,
                AfterSaleRow.customer_id == CheckoutRow.customer_id,
                AfterSaleRow.actor_subject == CheckoutRow.actor_subject,
                AfterSaleRow.cancelled_before_dispatch.is_(True),
            ).exists()
            priority = case(
                (or_(OrderRow.status == "cancelled", cancel_intent, cancelled_case), 2),
                (OrderRow.status.in_(("pending_payment", "paid", "processing")), 0),
                else_=1,
            )
            join_order = (OrderRow.tenant_id == CheckoutRow.tenant_id) & (
                OrderRow.id == CheckoutRow.order_id
            )
            statement = select(CheckoutRow, priority.label("queue_phase")).join(
                OrderRow, join_order,
            ).where(
                CheckoutRow.tenant_id == scope.tenant_id,
                CheckoutRow.customer_id == scope.customer_id,
                CheckoutRow.actor_subject == scope.subject,
                or_(~hidden, active_case),
            )
            if cursor is not None:
                value = str(cursor)
                phase: int | None = None
                if len(value) == 38 and value[1] == ":" and value[0] in "012":
                    phase, value = int(value[0]), value[2:]
                try:
                    identifier = UUID(value)
                except ValueError as cause:
                    raise PurchaseError("PURCHASE_NOT_FOUND") from cause
                previous = await self._owned_order(session, scope, identifier)
                if phase is None:
                    phase = await session.scalar(select(priority).select_from(CheckoutRow).join(
                        OrderRow, join_order,
                    ).where(CheckoutRow.tenant_id == scope.tenant_id,
                            CheckoutRow.order_id == previous.order_id))
                assert phase is not None
                statement = statement.where(
                    or_(priority > phase, and_(priority == phase,
                        tuple_(CheckoutRow.created_at, CheckoutRow.order_id)
                        < (previous.created_at, previous.order_id))),
                )
            queued = (
                await session.execute(
                    statement.order_by(
                        priority, CheckoutRow.created_at.desc(), CheckoutRow.order_id.desc()
                    ).limit(21)
                )
            ).all()
            rows = [entry[0] for entry in queued]
            images = await self._line_images(
                session,
                scope.tenant_id,
                (
                    PurchaseLine.model_validate(line).product_id
                    for row in rows[:20]
                    for line in row.items
                ),
            )
            aftersales = await self._order_aftersales(session, rows[:20])
            items = tuple(
                [await self._order_view(session, row, images, aftersales, False)
                 for row in rows[:20]]
            )
            result = PurchaseOrderPage(
                items=items,
                has_more=len(rows) > 20,
                next_cursor=f"{queued[19][1]}:{items[-1].order_id}" if len(rows) > 20 else None,
            )
            result._queue_phases = {entry[0].order_id: entry[1] for entry in queued[:20]}
            return result

    async def _closed_order_ids(
        self, session: AsyncSession, scope: PurchaseScope, cutoff: datetime,
    ) -> tuple[UUID, ...]:
        hidden = select(CustomerHiddenOrderRow.order_id).where(
            CustomerHiddenOrderRow.tenant_id == CheckoutRow.tenant_id,
            CustomerHiddenOrderRow.order_id == CheckoutRow.order_id,
            CustomerHiddenOrderRow.customer_id == CheckoutRow.customer_id,
            CustomerHiddenOrderRow.actor_subject == CheckoutRow.actor_subject,
        ).exists()
        active = select(AfterSaleRow.id).where(
            AfterSaleRow.tenant_id == CheckoutRow.tenant_id,
            AfterSaleRow.order_id == CheckoutRow.order_id,
            AfterSaleRow.customer_id == CheckoutRow.customer_id,
            AfterSaleRow.actor_subject == CheckoutRow.actor_subject,
            AfterSaleRow.status.not_in(("refunded", "rejected", "withdrawn")),
        ).exists()
        return tuple(await session.scalars(
            select(CheckoutRow.order_id).join(OrderRow, (
                (OrderRow.tenant_id == CheckoutRow.tenant_id)
                & (OrderRow.id == CheckoutRow.order_id)
            )).where(
                CheckoutRow.tenant_id == scope.tenant_id,
                CheckoutRow.customer_id == scope.customer_id,
                CheckoutRow.actor_subject == scope.subject,
                CheckoutRow.created_at <= cutoff,
                OrderRow.status.in_(("delivered", "cancelled", "refunded")),
                ~hidden, ~active,
            ).order_by(CheckoutRow.order_id)
        ))

    def _closed_digest(self, scope: PurchaseScope, cutoff: datetime, ids: tuple[UUID, ...]) -> str:
        return _digest([str(scope.tenant_id), str(scope.customer_id), scope.subject,
                        cutoff.isoformat(), [str(id) for id in ids]])

    @_safe
    async def closed_order_summary(self, scope: PurchaseScope) -> ClosedOrderPreview:
        async with self._transaction() as session:
            await self._customer(session, scope)
            cutoff = await self._clock(session)
            ids = await self._closed_order_ids(session, scope, cutoff)
            return ClosedOrderPreview(eligible_count=len(ids), cutoff=cutoff,
                                      selection_digest=self._closed_digest(scope, cutoff, ids))

    @_safe
    async def clear_closed_orders(
        self, scope: PurchaseScope, preview: ClosedOrderPreview,
    ) -> ClosedOrdersCleared:
        async with self._transaction() as session:
            await self._owner_lock(session, scope)
            now = await self._clock(session)
            if preview.cutoff > now:
                raise PurchaseError("INVALID_PURCHASE")
            owned = (
                CheckoutRow.tenant_id == scope.tenant_id,
                CheckoutRow.customer_id == scope.customer_id,
                CheckoutRow.actor_subject == scope.subject,
            )
            # Match the existing checkout -> order lock order. Aftersale creation
            # and fulfillment must take the same checkout lock before writing.
            await session.execute(select(CheckoutRow.order_id).where(*owned)
                                  .order_by(CheckoutRow.order_id).with_for_update())
            await session.execute(select(OrderRow.id).join(CheckoutRow, (
                (OrderRow.tenant_id == CheckoutRow.tenant_id)
                & (OrderRow.id == CheckoutRow.order_id)
            )).where(*owned).order_by(OrderRow.id).with_for_update(of=OrderRow))
            ids = await self._closed_order_ids(session, scope, preview.cutoff)
            if (len(ids) != preview.eligible_count
                    or self._closed_digest(scope, preview.cutoff, ids) != preview.selection_digest):
                raise PurchaseError("ORDER_STATE_CONFLICT")
            session.add_all([CustomerHiddenOrderRow(
                tenant_id=scope.tenant_id, order_id=id, customer_id=scope.customer_id,
                actor_subject=scope.subject, created_at=now,
            ) for id in ids])
            await session.flush()
            return ClosedOrdersCleared(cleared_count=len(ids), order_ids=ids)

    @_safe
    async def order_visibility(self, scope: PurchaseScope, order_id: UUID) -> PurchaseOrder:
        """Read visibility without checkout expiry, payment, fulfillment or refund side effects."""
        async with self._transaction() as session:
            await self._customer(session, scope)
            row = await self._owned_order(session, scope, order_id)
            return await self._order_view(session, row)

    @_safe
    async def hide_order(self, scope: PurchaseScope, order_id: UUID) -> PurchaseOrder:
        async with self._transaction() as session:
            await self._owner_lock(session, scope)
            row = await self._owned_order(session, scope, order_id)
            order = await session.get(OrderRow, (scope.tenant_id, order_id), with_for_update=True)
            assert order is not None
            active = await session.scalar(select(AfterSaleRow.id).where(
                AfterSaleRow.tenant_id == scope.tenant_id,
                AfterSaleRow.order_id == order_id,
                AfterSaleRow.customer_id == scope.customer_id,
                AfterSaleRow.actor_subject == scope.subject,
                AfterSaleRow.status.not_in(("refunded", "rejected", "withdrawn")),
            ).limit(1))
            if order.status not in {"delivered", "cancelled", "refunded"} or active is not None:
                raise PurchaseError("ORDER_STATE_CONFLICT")
            key = (scope.tenant_id, order_id, scope.customer_id, scope.subject)
            if await session.get(CustomerHiddenOrderRow, key) is None:
                session.add(CustomerHiddenOrderRow(
                    tenant_id=scope.tenant_id, order_id=order_id, customer_id=scope.customer_id,
                    actor_subject=scope.subject, created_at=await self._clock(session),
                ))
                await session.flush()
            return await self._order_view(session, row)

    @_safe
    async def cancel(self, scope: PurchaseScope, order_id: UUID, trace_id: UUID) -> PurchaseOrder:
        async with self._transaction() as session:
            await self._owner_lock(session, scope)
            row = await self._owned_order(session, scope, order_id)
            reason: Literal["user", "expired"] = (
                "expired" if row.expires_at <= await self._clock(session) else "user"
            )
            await self._release(session, row, reason, trace_id)
            return await self._order_view(session, row)

    @_safe
    async def expire(self) -> int:
        expired = 0
        for _ in range(20):
            if not await self._expire_one():
                break
            expired += 1
        return expired

    async def _expire_one(self) -> bool:
        # Release one order per transaction so workers never retain inventory
        # locks from an earlier order while acquiring another order's stock.
        async with self._transaction() as session:
            now = await self._clock(session)
            row = await session.scalar(
                select(CheckoutRow)
                .where(
                    CheckoutRow.reservation_status == "held",
                    CheckoutRow.expires_at <= now,
                    ~select(PaymentRow.id)
                    .where(
                        PaymentRow.tenant_id == CheckoutRow.tenant_id,
                        PaymentRow.order_id == CheckoutRow.order_id,
                    )
                    .exists(),
                )
                .order_by(CheckoutRow.expires_at, CheckoutRow.order_id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return False
            await self._release(session, row, "expired", row.trace_id)
            return True

    async def _has_payment(self, session: AsyncSession, row: CheckoutRow) -> bool:
        return (
            await session.scalar(
                select(PaymentRow.id).where(
                    PaymentRow.tenant_id == row.tenant_id,
                    PaymentRow.order_id == row.order_id,
                )
            )
            is not None
        )
