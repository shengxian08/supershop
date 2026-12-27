import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleInput
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.contracts import CatalogManagementError
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.models import ProductDraftRow, ProductRow
from tests.integration.commerce.test_customer_hidden_orders import delivered
from tests.integration.commerce.test_payments import PROVIDER
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    create,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("status", ["draft", "active", "archived"])
async def test_manager_removes_each_product_state_and_replays_without_destroying_records(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, status: str,
) -> None:
    current = await create(service)
    if status != "draft":
        method = service.publish if status == "active" else service.archive
        current = await method(actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(),
                               product_id=current.product.product_id,
                               expected_version=current.product.version)
    product, request = current.product, uuid4()
    result = await service.remove(actor=MANAGER, client_request_id=request, trace_id=uuid4(),
                                  product_id=product.product_id, expected_version=product.version)
    assert result.deleted and result.product_id == product.product_id
    assert result.version == product.version + 1 and not result.replayed
    replay = await service.remove(actor=MANAGER, client_request_id=request, trace_id=uuid4(),
                                  product_id=product.product_id, expected_version=product.version)
    assert replay.replayed and replay.version == result.version
    assert not (await service.list_products(actor=MANAGER)).items
    with pytest.raises(CatalogManagementError) as error:
        await service.get_product(actor=MANAGER, product_id=product.product_id)
    assert error.value.code == "PRODUCT_NOT_FOUND"
    assert (await service.list_audit(actor=MANAGER, product_id=product.product_id)).items
    async with factory() as session:
        row = await session.get(ProductRow, (MANAGER.tenant_id, product.product_id))
        assert row is not None and not row.is_active and row.archived_at is not None
        assert row.sku == product.sku and row.price_minor == product.price_minor
        assert await session.get(ProductDraftRow, (MANAGER.tenant_id, product.product_id))


async def test_editor_foreign_tenant_and_stale_version_cannot_remove_product(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    product = (await create(service)).product
    for actor, version, code in ((EDITOR, product.version, "FORBIDDEN"),
                                  (FOREIGN, product.version, "PRODUCT_NOT_FOUND"),
                                  (MANAGER, product.version + 1, "PRODUCT_VERSION_CONFLICT")):
        with pytest.raises(CatalogManagementError) as error:
            await service.remove(actor=actor, client_request_id=uuid4(), trace_id=uuid4(),
                                 product_id=product.product_id, expected_version=version)
        assert error.value.code == code
    assert (await service.get_product(actor=MANAGER, product_id=product.product_id)) == product


async def test_removal_keeps_original_order_inventory_and_aftersale_relationships(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
) -> None:
    purchases, order, product_id = await delivered(factory, service)
    aftersales = PostgresAfterSaleRepository(factory)
    receipt = await aftersales.create(scope(MANAGER), order.order_id, AfterSaleInput(
        client_request_id=uuid4(), reason="删除商品后仍要保留的售后申请",
    ), uuid4(), PROVIDER)
    order = await purchases.order(scope(MANAGER), order.order_id)
    before = await purchases.inventory(scope(MANAGER), product_id)
    product = await service.get_product(actor=MANAGER, product_id=product_id)
    await service.remove(actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(),
                         product_id=product_id, expected_version=product.version)
    assert await purchases.inventory(scope(MANAGER), product_id) == before
    assert await purchases.order(scope(MANAGER), order.order_id) == order
    assert (await aftersales.get(scope(MANAGER), receipt.case_id, merchant=False)) == receipt.result
    async with factory() as session:
        assert (await session.scalars(select(ProductRow))).all()


async def test_removal_request_ids_are_exact_and_cannot_cross_catalog_operations(
    service: CatalogManagementService,
) -> None:
    first = await create(service)
    second = await create(service, sku="SECOND-REMOVE")
    request = uuid4()
    result, replay = await asyncio.gather(*[
        service.remove(actor=MANAGER, client_request_id=request, trace_id=uuid4(),
                       product_id=first.product.product_id, expected_version=first.product.version)
        for _ in range(2)
    ])
    assert result.version == replay.version and result.replayed != replay.replayed
    for method in (service.remove, service.archive):
        with pytest.raises(CatalogManagementError) as error:
            await method(actor=MANAGER, client_request_id=request, trace_id=uuid4(),
                         product_id=second.product.product_id,
                         expected_version=second.product.version)
        assert error.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(CatalogManagementError) as error:
        await service.remove(actor=MANAGER, client_request_id=second.client_request_id,
                             trace_id=uuid4(), product_id=second.product.product_id,
                             expected_version=second.product.version)
    assert error.value.code == "IDEMPOTENCY_CONFLICT"


async def test_removal_migration_adds_only_an_empty_table_and_matches_orm(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService,
    migrated_postgres_url: str,
) -> None:
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext

    from ecommerce_agent.infrastructure.database.models import CatalogProductDeletionRow

    await create(service)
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

    # Only the disposable integration database is downgraded for upgrade acceptance.
    await asyncio.to_thread(command.downgrade, config, "20261022_0045")
    try:
        before = await snapshot()
        await asyncio.to_thread(command.upgrade, config, "20261022_0046")
        after = await snapshot()
        assert after.pop("catalog_product_deletions") == [] and after == before
        async with factory() as session:
            connection = await session.connection()
            diffs = await connection.run_sync(lambda sync: compare_metadata(
                MigrationContext.configure(sync, opts={"include_object":
                    lambda _obj, name, kind, _reflected, _compare:
                        kind != "table" or name == "catalog_product_deletions"}),
                CatalogProductDeletionRow.metadata,
            ))
            assert diffs == []
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
