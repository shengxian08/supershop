import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import PaymentError, PaymentNotification, ProviderSnapshot
from ecommerce_agent.commerce.purchasing import (
    CartChange,
    CheckoutInput,
    PurchaseError,
    PurchaseOrder,
    PurchaseScope,
    scope,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentEventRow, PaymentRow
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow
from tests.integration.commerce.test_purchasing import address, stocked
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
PROVIDER = "wechatpay:1234567890:wx1234567890123456"


async def prepared(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> tuple[PostgresPurchasingRepository, PostgresPaymentRepository, PurchaseOrder, UUID]:
    purchases, product_id = await stocked(factory, service)
    cart = await purchases.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(),
            expected_version=0,
            product_id=product_id,
            quantity=2,
        ),
        uuid4(),
    )
    order = await purchases.checkout(
        scope(MANAGER),
        CheckoutInput(
            client_request_id=uuid4(),
            cart_version=cart.version,
            quote_digest=cart.quote_digest,
            shipping=address(),
        ),
        uuid4(),
    )
    return purchases, PostgresPaymentRepository(factory), order, product_id


async def test_payment_consumes_stock_and_sets_paid_atomically_once(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository

    purchases, product_id = await stocked(factory, service)
    cart = await purchases.change_cart(
        scope(MANAGER),
        CartChange(
            client_request_id=uuid4(),
            expected_version=0,
            product_id=product_id,
            quantity=2,
        ),
        uuid4(),
    )
    order = await purchases.checkout(
        scope(MANAGER),
        CheckoutInput(
            client_request_id=uuid4(),
            cart_version=cart.version,
            quote_digest=cart.quote_digest,
            shipping=address(),
        ),
        uuid4(),
    )
    repo = PostgresPaymentRepository(factory)
    payment = await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    again = await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    assert again.payment_id == payment.payment_id and payment.state == "creating"
    work = await repo.claim(PROVIDER)
    assert work is not None
    paid = ProviderSnapshot("paid", work.command.trade_no, 200, "CNY", "wxtransaction001")
    await repo.apply(work, paid)
    await repo.apply(work, paid)
    assert (await repo.get(scope(MANAGER), order.order_id, PROVIDER)).state == "paid"
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "paid"
    stock = await purchases.inventory(scope(MANAGER), product_id)
    assert stock.on_hand == 3 and stock.reserved == 0 and stock.available == 3
    events = await purchases.inventory_events(scope(MANAGER), product_id)
    assert len([event for event in events if event.operation == "consume"]) == 1


@pytest.mark.parametrize(
    "scenario",
    [
        "cancel_before",
        "closed",
        "paid_wins",
        "unknown",
        "mismatch",
        "missing_submitted",
        "expired_guard",
        "lease",
        "cross_identity",
        "rollback",
        "replay",
        "notification",
        "duplicate_transaction",
    ],
)
async def test_payment_boundaries(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, scenario: str
) -> None:
    purchases, repo, order, product_id = await prepared(factory, service)
    request_id = uuid4()
    payment = await repo.start(scope(MANAGER), order.order_id, request_id, PROVIDER)
    if scenario == "cross_identity":
        for who in (
            scope(EDITOR),
            scope(FOREIGN),
            PurchaseScope(MANAGER.tenant_id, MANAGER.customer_id, "other"),
        ):
            for operation in (
                repo.get(who, order.order_id, PROVIDER),
                repo.cancel(who, order.order_id, PROVIDER),
                repo.start(who, order.order_id, uuid4(), PROVIDER),
            ):
                with pytest.raises(PaymentError) as denied:
                    await operation
                assert denied.value.code == "PAYMENT_NOT_FOUND"
        with pytest.raises(PaymentError) as changed:
            await repo.start(scope(MANAGER), order.order_id, request_id, "wechatpay:another")
        assert changed.value.code == "PAYMENT_REVIEW_REQUIRED"
        return
    if scenario == "replay":
        results = await asyncio.gather(
            *(repo.start(scope(MANAGER), order.order_id, request_id, PROVIDER) for _ in range(5))
        )
        assert {item.payment_id for item in results} == {payment.payment_id}
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(PaymentRow)) == 1
        return
    if scenario == "cancel_before":
        await repo.cancel(scope(MANAGER), order.order_id, PROVIDER)
    if scenario == "expired_guard":
        async with factory.begin() as session:
            await session.execute(
                update(CheckoutRow).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert await purchases.expire() == 0
        assert (await purchases.order(scope(MANAGER), order.order_id)).status == "pending_payment"
        with pytest.raises(PurchaseError) as blocked:
            await purchases.cancel(scope(MANAGER), order.order_id, uuid4())
        assert blocked.value.code == "PAYMENT_IN_PROGRESS"
        assert (await purchases.inventory(scope(MANAGER), product_id)).reserved == 2
        return
    work = await repo.claim(PROVIDER)
    assert work is not None
    if scenario == "lease":
        assert await repo.claim(PROVIDER) is None
        async with factory.begin() as session:
            await session.execute(
                update(PaymentRow).values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
            )
        newer = await repo.claim(PROVIDER)
        assert newer is not None and newer.lease != work.lease
        await repo.apply(
            work, ProviderSnapshot("paid", work.command.trade_no, 200, "CNY", "transaction1")
        )
        assert (await repo.get(scope(MANAGER), order.order_id, PROVIDER)).state == "creating"
        await repo.apply(
            newer, ProviderSnapshot("paid", work.command.trade_no, 200, "CNY", "transaction1")
        )
        assert (await repo.get(scope(MANAGER), order.order_id, PROVIDER)).state == "paid"
        return
    if scenario == "unknown":
        assert await repo.mark_submitted(work)
        await repo.fail(work, "PAYMENT_UNAVAILABLE")
        assert (
            await repo.get(scope(MANAGER), order.order_id, PROVIDER)
        ).failure_code == "PAYMENT_UNAVAILABLE"
        assert (await purchases.inventory(scope(MANAGER), product_id)).reserved == 2
        return
    if scenario == "notification":
        notice = PaymentNotification(
            "evt001", work.command.trade_no, "transaction1", 200, "CNY", "a" * 64
        )
        assert await repo.notify(PROVIDER, notice)
        assert await repo.notify(PROVIDER, notice)
        assert not await repo.notify("wechatpay:another", notice)
        assert (await purchases.order(scope(MANAGER), order.order_id)).status == "pending_payment"
        bad = PaymentNotification(
            "evt002", work.command.trade_no, "transaction1", 201, "CNY", "b" * 64
        )
        with pytest.raises(PaymentError):
            await repo.notify(PROVIDER, bad)
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(PaymentEventRow)) == 1
        return
    if scenario == "missing_submitted":
        assert await repo.mark_submitted(work)
        await repo.cancel(scope(MANAGER), order.order_id, PROVIDER)
        result = ProviderSnapshot("missing", work.command.trade_no)
    elif scenario == "cancel_before":
        result = ProviderSnapshot("missing", work.command.trade_no)
    elif scenario == "closed":
        assert await repo.mark_submitted(work)
        await repo.cancel(scope(MANAGER), order.order_id, PROVIDER)
        result = ProviderSnapshot("closed", work.command.trade_no, 200, "CNY")
    else:
        if scenario == "paid_wins":
            await repo.cancel(scope(MANAGER), order.order_id, PROVIDER)
        result = ProviderSnapshot(
            "paid",
            work.command.trade_no,
            201 if scenario == "mismatch" else 200,
            "CNY",
            "transaction1",
        )
    if scenario == "rollback":
        async with factory.begin() as session:
            await session.execute(
                text(
                    "ALTER TABLE inventory_events ADD CONSTRAINT fail_consume "
                    "CHECK (operation <> 'consume') NOT VALID"
                )
            )
        try:
            with pytest.raises(PaymentError):
                await repo.apply(work, result)
        finally:
            async with factory.begin() as session:
                await session.execute(
                    text("ALTER TABLE inventory_events DROP CONSTRAINT fail_consume")
                )
        assert (await repo.get(scope(MANAGER), order.order_id, PROVIDER)).state == "creating"
        assert (await purchases.inventory(scope(MANAGER), product_id)).reserved == 2
        assert (await purchases.order(scope(MANAGER), order.order_id)).status == "pending_payment"
        return
    if scenario == "duplicate_transaction":
        # Seed another scoped payment with the same channel transaction to exercise
        # duplicate financial reference protection without bypassing the unique constraint.
        await repo.apply(work, result)
        cart = await purchases.change_cart(
            scope(MANAGER),
            CartChange(
                client_request_id=uuid4(),
                expected_version=2,
                product_id=product_id,
                quantity=1,
            ),
            uuid4(),
        )
        second = await purchases.checkout(
            scope(MANAGER),
            CheckoutInput(
                client_request_id=uuid4(),
                cart_version=cart.version,
                quote_digest=cart.quote_digest,
                shipping=address(),
            ),
            uuid4(),
        )
        await repo.start(scope(MANAGER), second.order_id, uuid4(), PROVIDER)
        next_work = await repo.claim(PROVIDER)
        assert next_work is not None
        await repo.apply(
            next_work,
            ProviderSnapshot("paid", next_work.command.trade_no, 100, "CNY", "transaction1"),
        )
        assert (await repo.get(scope(MANAGER), second.order_id, PROVIDER)).state == "review"
        assert (await purchases.inventory(scope(MANAGER), product_id)).on_hand == 3
        return
    await repo.apply(work, result)
    current = await repo.get(scope(MANAGER), order.order_id, PROVIDER)
    expected = (
        "expired"
        if scenario in {"closed", "cancel_before"}
        else ("review" if scenario in {"mismatch", "missing_submitted"} else "paid")
    )
    assert current.state == expected
    stock = await purchases.inventory(scope(MANAGER), product_id)
    assert stock.on_hand == (3 if expected == "paid" else 5)
    assert stock.reserved == (2 if expected == "review" else 0)


async def test_long_chinese_description_is_valid_for_provider(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, repo, order, _ = await prepared(factory, service)
    async with factory.begin() as session:
        row = await session.get(CheckoutRow, (MANAGER.tenant_id, order.order_id))
        assert row is not None
        row.items = [{**row.items[0], "name": "耳机" * 80}]
    await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await repo.claim(PROVIDER)
    assert work is not None and 0 < len(work.command.description.encode()) <= 127


@pytest.mark.parametrize(
    "scenario", ["config_change", "near_expiry", "delayed_submit", "late_notification"]
)
async def test_payment_review_regressions(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, scenario: str
) -> None:
    purchases, repo, order, product_id = await prepared(factory, service)
    if scenario == "near_expiry":
        async with factory.begin() as session:
            await session.execute(
                update(CheckoutRow).values(expires_at=datetime.now(UTC) + timedelta(seconds=45))
            )
        with pytest.raises(PaymentError) as near:
            await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
        assert near.value.code == "PAYMENT_INVALID"
        assert (await purchases.inventory(scope(MANAGER), product_id)).reserved == 2
        return
    await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await repo.claim(PROVIDER)
    assert work is not None
    if scenario == "config_change":
        await repo.apply(
            work,
            ProviderSnapshot(
                "open",
                work.command.trade_no,
                200,
                "CNY",
                code_url="weixin://wxpay/bizpayurl/up?pr=oldmerchant",
            ),
        )
        for operation in (
            repo.get(scope(MANAGER), order.order_id, "wechatpay:changed"),
            repo.cancel(scope(MANAGER), order.order_id, "wechatpay:changed"),
        ):
            with pytest.raises(PaymentError) as changed:
                await operation
            assert changed.value.code == "PAYMENT_REVIEW_REQUIRED"
        assert await repo.claim("wechatpay:changed") is None
    elif scenario == "delayed_submit":
        async with factory.begin() as session:
            await session.execute(
                update(PaymentRow).values(expires_at=datetime.now(UTC) + timedelta(seconds=45))
            )
        assert not await repo.mark_submitted(work)
        next_work = await repo.claim(PROVIDER)
        assert next_work is not None and next_work.cancel_requested and not next_work.submitted
        await repo.apply(next_work, ProviderSnapshot("missing", work.command.trade_no))
        assert (await purchases.inventory(scope(MANAGER), product_id)).available == 5
    else:
        await repo.cancel(scope(MANAGER), order.order_id, PROVIDER)
        await repo.apply(work, ProviderSnapshot("missing", work.command.trade_no))
        assert (await repo.get(scope(MANAGER), order.order_id, PROVIDER)).state == "expired"
        await repo.notify(
            PROVIDER,
            PaymentNotification(
                "lateevent", work.command.trade_no, "unexpectedlatepayment", 200, "CNY", "c" * 64
            ),
        )
        next_work = await repo.claim(PROVIDER)
        assert next_work is not None
        await repo.apply(
            next_work,
            ProviderSnapshot("paid", work.command.trade_no, 200, "CNY", "unexpectedlatepayment"),
        )
        assert (await repo.get(scope(MANAGER), order.order_id, PROVIDER)).state == "review"
        assert (await purchases.inventory(scope(MANAGER), product_id)).on_hand == 5
