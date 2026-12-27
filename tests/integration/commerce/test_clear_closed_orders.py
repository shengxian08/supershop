import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleInput
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    CustomerHiddenOrderRow,
)
from tests.integration.commerce.test_customer_hidden_orders import delivered
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def clone_orders(
    factory: async_sessionmaker[AsyncSession], original: UUID,
    statuses: list[str], who: PurchaseScope,
) -> set[UUID]:
    ids = {uuid4() for _ in statuses}
    async with factory.begin() as session:
        source = await session.get(CheckoutRow, (MANAGER.tenant_id, original))
        assert source is not None
        for id, status in zip(sorted(ids), statuses, strict=True):
            session.add(OrderRow(
                tenant_id=who.tenant_id, id=id, customer_id=who.customer_id,
                order_no="TEST-CLEAR-" + id.hex, status=status, created_at=source.created_at,
                currency="CNY", total_amount_minor=200,
            ))
        await session.flush()
        session.add_all([CheckoutRow(
            tenant_id=who.tenant_id, order_id=id, customer_id=who.customer_id,
            actor_subject=who.subject, trace_id=uuid4(), shipping=source.shipping,
            items=source.items, created_at=source.created_at, expires_at=source.expires_at,
            reservation_status="released", cancelled_reason=None,
        ) for id in ids])
    return ids


async def test_clears_full_history_only_for_closed_owned_orders_without_active_aftersale(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    repo, original, product = await delivered(factory, service)
    who = scope(MANAGER)
    await PostgresAfterSaleRepository(factory).create(who, original.order_id, AfterSaleInput(
        client_request_id=uuid4(), reason="保留进行中的售后",
    ), uuid4(), PROVIDER)
    closed = await clone_orders(
        factory, original.order_id, ["delivered", "cancelled", "refunded"] * 9, who,
    )
    protected = await clone_orders(
        factory, original.order_id,
        ["pending_payment", "paid", "processing", "shipped", "refund_pending"], who,
    )
    for other in (replace(who, subject="other"), scope(EDITOR), scope(FOREIGN)):
        await clone_orders(factory, original.order_id, ["delivered"], other)
    stock = await repo.inventory(who, product)
    async with factory() as session:
        before = (await session.execute(select(OrderRow.id, OrderRow.status))).all()
    preview = await repo.closed_order_summary(who)
    assert preview.eligible_count == 27
    async with factory() as session:
        assert not (await session.scalars(select(CustomerHiddenOrderRow))).all()
    results = await asyncio.gather(repo.clear_closed_orders(who, preview),
                                   repo.clear_closed_orders(who, preview), return_exceptions=True)
    accepted = [result for result in results if not isinstance(result, BaseException)]
    assert len(accepted) == 1
    assert accepted[0].cleared_count == 27 and set(accepted[0].order_ids) == closed
    assert any(isinstance(result, PurchaseError) and result.code == "ORDER_STATE_CONFLICT"
               for result in results)
    assert (await repo.closed_order_summary(who)).eligible_count == 0
    assert await repo.inventory(who, product) == stock
    async with factory() as session:
        assert (await session.execute(select(OrderRow.id, OrderRow.status))).all() == before
        assert set(await session.scalars(select(CustomerHiddenOrderRow.order_id))) == closed
    for id in closed:
        assert (await repo.order(who, id)).hidden_from_customer
    visible = {item.order_id for item in (await repo.orders(who)).items}
    assert visible == protected | {original.order_id}


async def test_changed_or_future_preview_is_rejected_atomically_before_any_hide(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    repo, original, _ = await delivered(factory, service)
    who = scope(MANAGER)
    preview = await repo.closed_order_summary(who)
    assert preview.eligible_count == 1
    with pytest.raises(PurchaseError):
        await repo.clear_closed_orders(who, preview.model_copy(update={
            "cutoff": preview.cutoff + timedelta(days=1),
        }))
    await PostgresAfterSaleRepository(factory).create(who, original.order_id, AfterSaleInput(
        client_request_id=uuid4(), reason="预览后才申请的售后必须保留",
    ), uuid4(), PROVIDER)
    with pytest.raises(PurchaseError) as error:
        await repo.clear_closed_orders(who, preview)
    assert error.value.code == "ORDER_STATE_CONFLICT"
    async with factory() as session:
        assert not (await session.scalars(select(CustomerHiddenOrderRow))).all()


async def test_newly_closed_order_requires_a_new_confirmation_and_forged_owner_digest_fails(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    repo, original, _ = await delivered(factory, service)
    who = scope(MANAGER)
    preview = await repo.closed_order_summary(who)
    await clone_orders(factory, original.order_id, ["cancelled"], who)
    with pytest.raises(PurchaseError):
        await repo.clear_closed_orders(who, preview)
    with pytest.raises(PurchaseError):
        await repo.clear_closed_orders(replace(who, subject="other"), preview)
    async with factory() as session:
        assert not (await session.scalars(select(CustomerHiddenOrderRow))).all()


async def test_same_count_with_different_eligible_orders_still_requires_new_confirmation(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    repo, original, _ = await delivered(factory, service)
    who = scope(MANAGER)
    other = next(iter(await clone_orders(factory, original.order_id, ["paid"], who)))
    preview = await repo.closed_order_summary(who)
    assert preview.eligible_count == 1
    await PostgresAfterSaleRepository(factory).create(who, original.order_id, AfterSaleInput(
        client_request_id=uuid4(), reason="预览后申请售后",
    ), uuid4(), PROVIDER)
    async with factory.begin() as session:
        await session.execute(
            update(OrderRow).where(OrderRow.id == other).values(status="cancelled"),
        )
    assert (await repo.closed_order_summary(who)).eligible_count == 1
    with pytest.raises(PurchaseError) as error:
        await repo.clear_closed_orders(who, preview)
    assert error.value.code == "ORDER_STATE_CONFLICT"
    async with factory() as session:
        assert not (await session.scalars(select(CustomerHiddenOrderRow))).all()
