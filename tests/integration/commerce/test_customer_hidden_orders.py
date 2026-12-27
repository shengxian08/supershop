import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleInput
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.fulfillment import DispatchInput, ReceiveInput
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseOrder, scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.purchasing_models import CustomerHiddenOrderRow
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


async def delivered(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> tuple[PostgresPurchasingRepository, PurchaseOrder, UUID]:
    purchases, order, product = await paid_order(factory, service)
    fulfillment, who = PostgresFulfillmentRepository(factory), scope(MANAGER)
    view = await fulfillment.dispatch(who, order.order_id, DispatchInput(
        client_request_id=uuid4(), carrier="测试承运商", tracking_number="TEST-HIDE-1",
    ), uuid4())
    assert view.shipment is not None
    await fulfillment.receive(who, order.order_id, ReceiveInput(
        client_request_id=uuid4(), shipment_id=view.shipment.shipment_id,
    ), uuid4())
    return purchases, await purchases.order(who, order.order_id), product


async def test_hidden_closed_order_stays_readable_and_never_changes_business_facts(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, original, product = await delivered(factory, service)
    who = scope(MANAGER)
    inventory = await purchases.inventory(who, product)
    result, replay = await asyncio.gather(
        purchases.hide_order(who, original.order_id),
        purchases.hide_order(who, original.order_id),
    )
    assert result == replay and result.hidden_from_customer
    assert result.model_copy(update={"hidden_from_customer": False}) == original
    assert not (await purchases.orders(who)).items
    assert (await PostgresPurchasingRepository(factory).order(who, original.order_id)) == result
    assert await purchases.inventory(who, product) == inventory
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(OrderRow)) == 1
    for other in (
        replace(who, subject="other"), replace(who, customer_id=EDITOR.customer_id),
        replace(who, tenant_id=FOREIGN.tenant_id),
    ):
        with pytest.raises(PurchaseError) as error:
            await purchases.hide_order(other, original.order_id)
        assert error.value.code == "PURCHASE_NOT_FOUND"
    # Merchant visibility is independent of the customer's list choice.
    detail = await PostgresFulfillmentRepository(factory).detail(who, original.order_id)
    assert detail.order.order_id == original.order_id


async def business_snapshot(factory: async_sessionmaker[AsyncSession]) -> dict[str, object]:
    async with factory() as session:
        tables = (await session.scalars(text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_type='BASE TABLE' "
            "AND table_name != 'customer_hidden_orders' ORDER BY table_name"
        ))).all()
        return {table: await session.scalar(text(
            f'SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text), '
            f"'[]'::jsonb) FROM public.\"{table}\" t"
        )) for table in tables}


async def test_shipped_order_cannot_be_deleted_and_keeps_payment_stock_and_shipment(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, original, product = await paid_order(factory, service)
    who, fulfillment = scope(MANAGER), PostgresFulfillmentRepository(factory)
    before_shipment = await fulfillment.dispatch(who, original.order_id, DispatchInput(
        client_request_id=uuid4(), carrier="测试快递", tracking_number="KEEP-SHIPMENT",
    ), uuid4())
    before = await business_snapshot(factory)
    with pytest.raises(PurchaseError) as error:
        await purchases.hide_order(who, original.order_id)
    assert error.value.code == "ORDER_STATE_CONFLICT"
    assert (await purchases.orders(who)).items[0].status == "shipped"
    assert (await fulfillment.get(who, original.order_id)) == before_shipment
    assert await business_snapshot(factory) == before
    assert (await purchases.inventory(who, product)).on_hand >= 0
    recovered = await PostgresPurchasingRepository(factory).order_visibility(who, original.order_id)
    assert not recovered.hidden_from_customer
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(CustomerHiddenOrderRow)) == 0


async def test_hiding_and_visibility_recovery_never_expire_or_cancel_an_unpaid_order(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    from ecommerce_agent.infrastructure.database.purchasing_models import CheckoutRow

    purchases, _, original, _ = await prepared(factory, service)
    who = scope(MANAGER)
    async with factory.begin() as session:
        await session.execute(text(
            "UPDATE order_checkouts SET expires_at=now()-interval '1 second' WHERE order_id=:id"
        ), {"id": original.order_id})
        row = await session.get(CheckoutRow, (who.tenant_id, original.order_id))
        assert row is not None and row.reservation_status == "held"
    before = await business_snapshot(factory)
    read = await purchases.order_visibility(who, original.order_id)
    assert read.status == "pending_payment" and not read.hidden_from_customer
    with pytest.raises(PurchaseError) as error:
        await purchases.hide_order(who, original.order_id)
    assert error.value.code == "ORDER_STATE_CONFLICT"
    assert (await purchases.order_visibility(who, original.order_id)) == read
    assert await business_snapshot(factory) == before


async def test_new_aftersale_makes_deleted_order_visible_and_blocks_another_delete(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, order, _ = await delivered(factory, service)
    who, aftersales = scope(MANAGER), PostgresAfterSaleRepository(factory)
    await purchases.hide_order(who, order.order_id)
    receipt = await aftersales.create(who, order.order_id, AfterSaleInput(
        client_request_id=uuid4(), reason="隐藏订单后的售后仍要正常处理",
    ), uuid4(), PROVIDER)
    before = await business_snapshot(factory)
    visible = (await purchases.orders(who)).items[0]
    assert not visible.hidden_from_customer and visible.aftersale is not None
    with pytest.raises(PurchaseError) as error:
        await purchases.hide_order(who, order.order_id)
    assert error.value.code == "ORDER_STATE_CONFLICT"
    assert await aftersales.get(who, receipt.case_id) == receipt.result
    assert await business_snapshot(factory) == before


async def test_visibility_migration_only_adds_an_empty_table_and_keeps_existing_rows(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str,
) -> None:
    await delivered(factory, service)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", migrated_postgres_url)

    async def snapshot() -> dict[str, object]:
        async with factory() as session:
            tables = (await session.scalars(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='public' AND table_type='BASE TABLE' "
                "AND table_name != 'alembic_version' ORDER BY table_name"
            ))).all()
            return {table: await session.scalar(text(
                f'SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text), '
                f"'[]'::jsonb) FROM public.\"{table}\" t"
            )) for table in tables}

    # This URL belongs only to the disposable integration PostgreSQL container.
    await asyncio.to_thread(command.downgrade, config, "20261021_0044")
    try:
        before = await snapshot()
        await asyncio.to_thread(command.upgrade, config, "20261022_0045")
        after = await snapshot()
        assert after.pop("customer_hidden_orders") == []
        assert after == before
        # Retired account tables predate this change and have no active ORM models.
        # Compare this additive table against its ORM definition independently.
        async with factory() as session:
            connection = await session.connection()
            diffs = await connection.run_sync(lambda sync: compare_metadata(
                MigrationContext.configure(sync, opts={"include_object":
                    lambda _obj, name, kind, _reflected, _compare:
                        kind != "table" or name == "customer_hidden_orders"}),
                CustomerHiddenOrderRow.metadata,
            ))
            assert diffs == []
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
