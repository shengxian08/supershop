"""Customer cancellation uses real checkout/payment locks and original-channel refunds."""

import asyncio
from dataclasses import replace
from typing import Literal
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleInput, RefundError, RefundSnapshot
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.fulfillment import DispatchInput, FulfillmentView
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseOrder, scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow, OrderRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryEventRow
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


@pytest.mark.parametrize("status", ["paid", "processing"])
async def test_customer_cancellation_restocks_once_and_refunds_truthfully(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, status: str,
) -> None:
    purchases, order, product = await paid_order(factory, service)
    repo, who, request = PostgresAfterSaleRepository(factory), scope(MANAGER), uuid4()
    assert callable(getattr(repo, "cancel_before_dispatch", None))
    # Cancellation is customer policy; this customer does not have merchant approval power.
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).values(is_active=False))
        await session.execute(update(OrderRow).values(status=status))
    result = await repo.cancel_before_dispatch(who, order.order_id, request, uuid4(), PROVIDER)
    assert result.status == "refund_pending" and result.cancelled_reason is None
    assert result.cancellation_requested and result.aftersale is not None
    assert result.aftersale.cancelled_before_dispatch
    assert await repo.cancel_before_dispatch(who, order.order_id, request, uuid4(), None) == result
    repeated = await repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(), PROVIDER)
    assert repeated == result
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 1
        assert await session.scalar(select(func.count()).select_from(AfterSaleRow)) == 1
        assert await session.scalar(select(func.count()).select_from(InventoryEventRow).where(
            InventoryEventRow.operation == "return")) == 1
    work = await repo.claim(PROVIDER)
    assert work is not None and await repo.mark_submitted(work)
    cmd = work.command
    await repo.apply(work, RefundSnapshot(
        "succeeded", cmd.refund_no, cmd.trade_no, cmd.total_minor, cmd.refund_minor,
        cmd.currency, cmd.transaction_id, "cancel-refund",
    ))
    final = await purchases.order(who, order.order_id)
    assert final.status == "refunded" and final.cancellation_requested
    assert await repo.cancel_before_dispatch(who, order.order_id, request, uuid4(), None) == final
    assert final.aftersale is not None
    assert (await repo.get(who, final.aftersale.case_id)).case.restocked
    # Five units were stocked before two were paid, and both are now returned.
    async with factory() as session:
        from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
        stock = await session.get(InventoryRow, (who.tenant_id, product))
        assert stock is not None and stock.on_hand == 5 and stock.reserved == 0


@pytest.mark.parametrize("identity", ["customer", "subject", "tenant"])
async def test_cancel_is_strictly_owned(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, identity: str,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    who = {"customer": scope(EDITOR), "tenant": scope(FOREIGN),
           "subject": replace(scope(MANAGER), subject="different")}[identity]
    repo = PostgresAfterSaleRepository(factory)
    with pytest.raises(PurchaseError) as caught:
        await repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(), PROVIDER)
    assert caught.value.code == "PURCHASE_NOT_FOUND"
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "paid"


async def test_unpaid_cancel_without_payment_releases_reservation_and_replays(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, _, order, product = await prepared(factory, service)
    repo, who, request = PostgresAfterSaleRepository(factory), scope(MANAGER), uuid4()
    before = await purchases.inventory(who, product)
    cancelled = await repo.cancel_before_dispatch(who, order.order_id, request, uuid4(), None)
    assert cancelled.status == "cancelled" and cancelled.cancelled_reason == "user"
    replayed = await repo.cancel_before_dispatch(who, order.order_id, request, uuid4(), None)
    assert replayed == cancelled
    after = await purchases.inventory(who, product)
    assert after.reserved == before.reserved - 2 and after.on_hand == before.on_hand


@pytest.mark.parametrize("settlement", ["paid", "closed"])
@pytest.mark.parametrize("payment_state", ["creating", "open", "processing"])
async def test_payment_close_race_keeps_stock_until_verified_then_honors_cancellation(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    settlement: Literal["paid", "closed"], payment_state: str,
) -> None:
    purchases, payments, order, product = await prepared(factory, service)
    who, repo = scope(MANAGER), PostgresAfterSaleRepository(factory)
    await payments.start(who, order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    async with factory.begin() as session:
        await session.execute(update(PaymentRow).values(state=payment_state))
    pending = await repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(), PROVIDER)
    assert pending.status == "pending_payment" and pending.cancellation_requested
    assert (await purchases.inventory(who, product)).reserved == 2
    await payments.apply(work, ProviderSnapshot(
        settlement, work.command.trade_no,
        order.total_amount_minor if settlement == "paid" else None,
        "CNY" if settlement == "paid" else None,
        "raced-paid" if settlement == "paid" else None,
    ))
    if settlement == "closed":
        assert (await purchases.order(who, order.order_id)).status == "cancelled"
        assert (await purchases.inventory(who, product)).reserved == 0
        return
    with pytest.raises(PurchaseError):
        await PostgresFulfillmentRepository(factory).dispatch(who, order.order_id, DispatchInput(
            client_request_id=uuid4(), carrier="Carrier", tracking_number="RACE"), uuid4())
    assert await repo.reconcile_cancellations(PROVIDER) == 1
    assert await repo.reconcile_cancellations(PROVIDER) == 0
    current = await purchases.order(who, order.order_id)
    assert current.status == "refund_pending" and current.cancellation_requested
    assert await repo.claim(PROVIDER) is not None
    assert (await purchases.inventory(who, product)).on_hand == 5


async def test_dispatch_and_cancellation_serialize_with_one_winner(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    who, repo = scope(MANAGER), PostgresAfterSaleRepository(factory)
    results = await asyncio.gather(
        repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(), PROVIDER),
        PostgresFulfillmentRepository(factory).dispatch(who, order.order_id, DispatchInput(
            client_request_id=uuid4(), carrier="Carrier", tracking_number="RACE"), uuid4()),
        return_exceptions=True,
    )
    assert sum(isinstance(r, PurchaseError) for r in results) == 1
    assert sum(isinstance(r, (PurchaseOrder, FulfillmentView)) for r in results) == 1
    assert (await purchases.order(who, order.order_id)).status in {"shipped", "refund_pending"}


@pytest.mark.parametrize("conflict", ["ordinary_case", "provider", "amount", "shipped"])
async def test_cancellation_rejects_unsafe_admission(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, conflict: str,
) -> None:
    purchases, order, product = await paid_order(factory, service)
    repo, who = PostgresAfterSaleRepository(factory), scope(MANAGER)
    if conflict == "ordinary_case":
        await repo.create(who, order.order_id, AfterSaleInput(
            client_request_id=uuid4(), reason="Ordinary manual review"), uuid4(), PROVIDER)
    elif conflict == "amount":
        async with factory.begin() as session:
            await session.execute(update(OrderRow).values(total_amount_minor=999))
    elif conflict == "shipped":
        await PostgresFulfillmentRepository(factory).dispatch(who, order.order_id, DispatchInput(
            client_request_id=uuid4(), carrier="Carrier", tracking_number="SHIPPED"), uuid4())
    before = await purchases.inventory(who, product)
    with pytest.raises((PurchaseError, RefundError)):
        await repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(),
                                         "wrong" if conflict == "provider" else PROVIDER)
    assert await purchases.inventory(who, product) == before
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 0


async def test_refund_failure_never_claims_money_returned(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, order, _ = await paid_order(factory, service)
    repo, who = PostgresAfterSaleRepository(factory), scope(MANAGER)
    await repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(), PROVIDER)
    work = await repo.claim(PROVIDER)
    assert work is not None
    await repo.fail(work, "REFUND_VERIFICATION_FAILED")
    current = await purchases.order(who, order.order_id)
    assert current.status == "refund_pending" and current.aftersale is not None
    assert current.aftersale.status == "review" and current.aftersale.cancelled_before_dispatch


async def test_cancellation_request_cannot_reuse_checkout_or_other_order_receipt(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    from ecommerce_agent.infrastructure.database.purchasing_models import PurchaseReceiptRow
    async with factory() as session:
        checkout_id = await session.scalar(select(PurchaseReceiptRow.request_id).where(
            PurchaseReceiptRow.kind == "checkout"))
        assert checkout_id is not None
    with pytest.raises(PurchaseError, match="Commerce"):
        await PostgresAfterSaleRepository(factory).cancel_before_dispatch(
            scope(MANAGER), order.order_id, checkout_id, uuid4(), PROVIDER)


async def test_legacy_payment_cancel_flag_does_not_authorize_refund_or_block_dispatch(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, order, product = await paid_order(factory, service)
    async with factory.begin() as session:
        await session.execute(update(PaymentRow).values(
            cancel_requested=True, cancel_reason="user"
        ))
    repo, who = PostgresAfterSaleRepository(factory), scope(MANAGER)
    before = await purchases.inventory(who, product)
    assert await repo.reconcile_cancellations(PROVIDER) == 0
    assert not (await purchases.order(who, order.order_id)).cancellation_requested
    await PostgresFulfillmentRepository(factory).dispatch(who, order.order_id, DispatchInput(
        client_request_id=uuid4(), carrier="Carrier", tracking_number="LEGACY"), uuid4())
    assert await purchases.inventory(who, product) == before
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 0


async def test_actual_shipment_blocks_even_when_order_status_incorrectly_says_paid(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    who = scope(MANAGER)
    await PostgresFulfillmentRepository(factory).dispatch(who, order.order_id, DispatchInput(
        client_request_id=uuid4(), carrier="Carrier", tracking_number="ACTUAL"), uuid4())
    async with factory.begin() as session:
        await session.execute(update(OrderRow).values(status="paid"))
    with pytest.raises(PurchaseError):
        await PostgresAfterSaleRepository(factory).cancel_before_dispatch(
            who, order.order_id, uuid4(), uuid4(), PROVIDER)


async def test_two_custom_requests_still_restock_and_admit_exactly_once(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    _, order, _ = await paid_order(factory, service)
    repo, who = PostgresAfterSaleRepository(factory), scope(MANAGER)
    results = await asyncio.gather(*(
        repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(), PROVIDER)
        for _ in range(2)
    ))
    assert results[0] == results[1]
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 1
        assert await session.scalar(select(func.count()).select_from(InventoryEventRow).where(
            InventoryEventRow.operation == "return")) == 1


async def test_new_payment_cancellation_is_reconciled_by_existing_refund_worker(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    from typing import cast
    from unittest.mock import AsyncMock

    from ecommerce_agent.commerce.aftersales import RefundProvider
    from ecommerce_agent.commerce.aftersales_service import AfterSaleService

    purchases, payments, order, _ = await prepared(factory, service)
    repo, who = PostgresAfterSaleRepository(factory), scope(MANAGER)
    await payments.start(who, order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    await repo.cancel_before_dispatch(who, order.order_id, uuid4(), uuid4(), PROVIDER)
    await payments.apply(work, ProviderSnapshot(
        "paid", work.command.trade_no, order.total_amount_minor, "CNY", "worker-race"))
    provider = AsyncMock(spec=RefundProvider)
    provider.key = PROVIDER

    async def query(command: object) -> RefundSnapshot:
        from ecommerce_agent.commerce.aftersales import RefundCommand
        assert isinstance(command, RefundCommand)
        return RefundSnapshot("missing", command.refund_no, command.trade_no)

    async def submit(command: object) -> RefundSnapshot:
        from ecommerce_agent.commerce.aftersales import RefundCommand
        assert isinstance(command, RefundCommand)
        return RefundSnapshot(
            "succeeded", command.refund_no, command.trade_no, command.total_minor,
            command.refund_minor, command.currency, command.transaction_id, "worker-refund",
        )

    provider.query.side_effect, provider.submit.side_effect = query, submit
    assert await AfterSaleService(repo, cast(RefundProvider, provider)).tick()
    assert (await purchases.order(who, order.order_id)).status == "refunded"
    provider.submit.assert_awaited_once()


async def test_accepted_cancellation_cannot_be_replaced_with_an_unrelated_manual_case(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    _, payments, order, _ = await prepared(factory, service)
    repo, who = PostgresAfterSaleRepository(factory), scope(MANAGER)
    await payments.start(who, order.order_id, uuid4(), PROVIDER)
    work = await payments.claim(PROVIDER)
    assert work is not None
    request = uuid4()
    await repo.cancel_before_dispatch(who, order.order_id, request, uuid4(), PROVIDER)
    await payments.apply(work, ProviderSnapshot(
        "paid", work.command.trade_no, order.total_amount_minor, "CNY", "replacement-race"))
    with pytest.raises(PurchaseError):
        await repo.create(who, order.order_id, AfterSaleInput(
            client_request_id=uuid4(), reason="Unrelated new manual case"), uuid4(), PROVIDER)
    with pytest.raises(PurchaseError) as conflict:
        await repo.cancel_before_dispatch(who, uuid4(), request, uuid4(), PROVIDER)
    assert conflict.value.code == "PURCHASE_CONFLICT"
    assert await repo.reconcile_cancellations(PROVIDER) == 1
