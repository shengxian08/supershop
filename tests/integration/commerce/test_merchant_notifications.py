"""A verified payment reaches the merchant independently of the buyer's browser."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.fulfillment import DispatchInput
from ecommerce_agent.commerce.payments import PaymentError, ProviderSnapshot
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.merchant_notification_models import (
    MerchantOrderNotificationRow,
)
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipRow,
    OrderRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_payments import PROVIDER, prepared
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_dispatch_pending_count_survives_read_and_clears_only_after_dispatch(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo = PostgresFulfillmentRepository(factory)
    assert (await repo.notifications(scope(MANAGER))).pending_dispatch_count == 1
    await repo.read_notification(scope(MANAGER), order.order_id)
    read = await repo.notifications(scope(MANAGER))
    assert read.unread_count == 0 and read.pending_dispatch_count == 1
    assert read.items[0].order.status == "paid"
    await repo.dispatch(
        scope(MANAGER),
        order.order_id,
        DispatchInput(
            client_request_id=uuid4(),
            carrier="Test",
            tracking_number="QA-DISPATCH-1",
        ),
        uuid4(),
    )
    shipped = await PostgresFulfillmentRepository(factory).notifications(scope(MANAGER))
    assert shipped.pending_dispatch_count == 0 and shipped.items[0].order.status == "shipped"


async def test_dispatch_queue_priority_cursor_survives_an_anchor_being_shipped(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    identifiers: list[UUID] = [order.order_id]
    async with factory.begin() as session:
        original = await session.get(OrderRow, (MANAGER.tenant_id, order.order_id))
        checkout = await session.get(CheckoutRow, (MANAGER.tenant_id, order.order_id))
        notice = await session.get(
            MerchantOrderNotificationRow, (MANAGER.tenant_id, order.order_id)
        )
        assert original and checkout and notice
        for index in range(1, 45):
            identifier = uuid4()
            identifiers.append(identifier)
            session.add(
                OrderRow(
                    **{
                        **{c.name: getattr(original, c.name) for c in OrderRow.__table__.columns},
                        "id": identifier,
                        "order_no": f"EC-DISPATCH-QUEUE-{index}",
                        "status": "paid" if index < 25 else "shipped",
                    }
                )
            )
        await session.flush()
        for identifier in identifiers[1:]:
            session.add(
                CheckoutRow(
                    **{
                        **{
                            c.name: getattr(checkout, c.name) for c in CheckoutRow.__table__.columns
                        },
                        "order_id": identifier,
                    }
                )
            )
        await session.flush()
        for index, identifier in enumerate(identifiers[1:], 1):
            session.add(
                MerchantOrderNotificationRow(
                    tenant_id=MANAGER.tenant_id,
                    order_id=identifier,
                    occurred_at=notice.occurred_at + timedelta(seconds=index),
                )
            )
    repo = PostgresFulfillmentRepository(factory)
    first = await repo.notifications(scope(MANAGER))
    assert first.pending_dispatch_count == 25 and first.has_more and first.next_cursor
    assert all(item.order.status == "paid" for item in first.items)
    assert first.next_cursor.startswith("0:")
    anchor = first.items[-1].order.order_id
    async with factory.begin() as session:
        await session.execute(
            update(OrderRow)
            .where(
                OrderRow.tenant_id == MANAGER.tenant_id,
                OrderRow.id == anchor,
            )
            .values(status="shipped")
        )
    seen = {item.order.order_id for item in first.items}
    cursor = first.next_cursor
    pending_tail: set[UUID] = set()
    for _ in range(4):
        following = await repo.notifications(scope(MANAGER), cursor)
        assert following.pending_dispatch_count == 24
        seen.update(item.order.order_id for item in following.items)
        pending_tail.update(
            item.order.order_id for item in following.items if item.order.status == "paid"
        )
        if not following.has_more:
            break
        assert following.next_cursor
        cursor = following.next_cursor
    else:
        pytest.fail("Notification queue failed to reach its end")
    assert seen == set(identifiers)
    assert pending_tail == set(identifiers[:25]) - {item.order.order_id for item in first.items}
    assert not (await repo.notifications(scope(FOREIGN))).items
    with pytest.raises(PurchaseError):
        await repo.notifications(scope(FOREIGN), first.next_cursor)


async def test_payment_notification_is_atomic_once_and_survives_restart(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    purchases, payments, order, _ = await prepared(factory, service)
    merchant = PostgresFulfillmentRepository(factory)
    assert (await merchant.notifications(scope(MANAGER))).unread_count == 0
    await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    # Even a payment request is not a paid-order notification.
    assert not (await merchant.notifications(scope(MANAGER))).items
    snapshot = ProviderSnapshot(
        "paid",
        work.command.trade_no,
        order.total_amount_minor,
        "CNY",
        "notice-transaction",
    )
    await payments.apply(work, snapshot)
    await payments.apply(work, snapshot)
    page = await PostgresFulfillmentRepository(factory).notifications(scope(MANAGER))
    assert page.unread_count == 1 and len(page.items) == 1
    notice = page.items[0]
    assert notice.kind == "order_paid" and notice.order.order_id == order.order_id
    assert notice.order.status == "paid" and notice.order.items[0].name == order.items[0].name
    assert "shipping" not in page.model_dump_json() and "phone" not in page.model_dump_json()
    await merchant.read_notification(scope(MANAGER), notice.notification_id)
    await merchant.read_notification(scope(MANAGER), notice.notification_id)
    after = await PostgresFulfillmentRepository(factory).notifications(scope(MANAGER))
    assert after.unread_count == 0 and after.items[0].read_at is not None
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "paid"


async def test_unverified_payment_never_notifies(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, payments, order, _ = await prepared(factory, service)
    await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    await payments.apply(work, ProviderSnapshot("paid", work.command.trade_no, 1, "CNY", "bad"))
    assert not (await PostgresFulfillmentRepository(factory).notifications(scope(MANAGER))).items


async def test_failure_after_event_rolls_back_payment_stock_and_notification(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    before = await purchases.inventory(scope(MANAGER), product_id)
    consume = payments._consume

    async def fail_after_consume(
        session: AsyncSession,
        checkout: CheckoutRow,
        payment: PaymentRow,
    ) -> bool:
        await consume(session, checkout, payment)
        raise PaymentError("PAYMENT_STORAGE_UNAVAILABLE")

    monkeypatch.setattr(payments, "_consume", fail_after_consume)
    with pytest.raises(PaymentError):
        await payments.apply(
            work,
            ProviderSnapshot(
                "paid",
                work.command.trade_no,
                order.total_amount_minor,
                "CNY",
                "rolled-back",
            ),
        )
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "pending_payment"
    assert await purchases.inventory(scope(MANAGER), product_id) == before
    assert not (await PostgresFulfillmentRepository(factory).notifications(scope(MANAGER))).items


async def test_notification_permissions_and_read_ownership(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, payments, order, _ = await prepared(factory, service)
    await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    await payments.apply(
        work,
        ProviderSnapshot(
            "paid",
            work.command.trade_no,
            order.total_amount_minor,
            "CNY",
            "scope-transaction",
        ),
    )
    repo = PostgresFulfillmentRepository(factory)
    notice = (await repo.notifications(scope(MANAGER))).items[0]
    assert not (await repo.notifications(scope(FOREIGN))).items
    with pytest.raises(PurchaseError, match="Commerce operation") as missing:
        await repo.read_notification(scope(FOREIGN), notice.notification_id)
    assert missing.value.code == "PURCHASE_NOT_FOUND"
    for who in [scope(EDITOR), PurchaseScope(MANAGER.tenant_id, MANAGER.customer_id, "other")]:
        with pytest.raises(PurchaseError) as denied:
            await repo.notifications(who)
        assert denied.value.code == "PURCHASE_FORBIDDEN"
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).values(is_active=False))
    with pytest.raises(PurchaseError) as denied:
        await repo.read_notification(scope(MANAGER), notice.notification_id)
    assert denied.value.code == "PURCHASE_FORBIDDEN"


async def test_order_images_use_current_published_photos_without_changing_snapshot(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    asset = uuid4()
    async with factory.begin() as session:
        await session.execute(
            update(ProductRow)
            .where(ProductRow.id == product_id)
            .values(
                images=[{"asset_id": str(asset), "alt": "商品实拍"}],
                name="新名称",
                price_minor=999,
            )
        )
    current = await purchases.order(scope(MANAGER), order.order_id)
    assert current.items[0].images[0].asset_id == asset
    assert current.items[0].name == order.items[0].name
    assert current.total_amount_minor == order.total_amount_minor
    await payments.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    await payments.apply(
        work,
        ProviderSnapshot(
            "paid",
            work.command.trade_no,
            order.total_amount_minor,
            "CNY",
            "photo-transaction",
        ),
    )
    summary = (await PostgresFulfillmentRepository(factory).orders(scope(MANAGER))).items[0]
    assert summary.items[0].images == current.items[0].images
    async with factory.begin() as session:
        await session.execute(
            update(ProductRow).where(ProductRow.id == product_id).values(is_active=False)
        )
    assert (await purchases.order(scope(MANAGER), order.order_id)).items[0].images == ()
