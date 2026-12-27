from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.shopping import ProductSpecifications
from ecommerce_agent.infrastructure.database.models import ProductDraftRow, ProductRow, TenantRow
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_repository import (
    SqlAlchemyCatalogQueryRepository,
)
from ecommerce_agent.modules.catalog.queries import CatalogQueryService
from ecommerce_agent.presentation.models import ProductDetailData
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_product_detail import GetProductDetailTool
from ecommerce_agent.tools.contracts import ToolContext, ToolSuccess
from ecommerce_agent.tools.errors import ToolRejectedError
from tests.integration.modules.catalog.test_sqlalchemy_catalog_query_repository import (
    session_factory,
)

__all__ = ["session_factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
TENANT = UUID(int=9001)
FOREIGN = UUID(int=9002)
PRODUCT = UUID(int=9101)
UNKNOWN = UUID(int=9102)
UNSOURCED = UUID(int=9103)
INACTIVE = UUID(int=9104)
FOREIGN_ONLY = UUID(int=9105)
INVALID = UUID(int=9106)
NO_INVENTORY = UUID(int=9107)
SPECS = ProductSpecifications(
    product_type="headphones",
    wearing_style="over_ear",
    weight_g=215,
    battery_hours=35,
    noise_cancelling=True,
    use_cases=("commute",),
    source="synthetic demo specifications",
)


async def seed_details(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory.begin() as session:
        session.add_all([TenantRow(id=TENANT), TenantRow(id=FOREIGN)])
        await session.flush()
        for tenant, product, specs, active in (
            (TENANT, PRODUCT, SPECS.model_dump(mode="json"), True),
            (FOREIGN, PRODUCT, SPECS.model_dump(mode="json"), True),
            (TENANT, UNKNOWN, {}, True),
            (TENANT, UNSOURCED, {"weight_g": 1, "battery_hours": 99}, True),
            (TENANT, INACTIVE, SPECS.model_dump(mode="json"), False),
            (FOREIGN, FOREIGN_ONLY, SPECS.model_dump(mode="json"), True),
            (
                TENANT,
                INVALID,
                {"source": "synthetic demo", "weight_g": "1", "internal": "PRIVATE_SPEC"},
                True,
            ),
            (TENANT, NO_INVENTORY, SPECS.model_dump(mode="json"), True),
        ):
            session.add(
                ProductRow(
                    tenant_id=tenant,
                    id=product,
                    sku=f"PUBLIC-{product}",
                    name="公开耳机" if tenant == TENANT else "其他租户耳机",
                    description="发布的公开说明",
                    price_minor=29900 if tenant == TENANT else 99900,
                    currency="CNY",
                    is_active=active,
                    specifications=specs,
                    category="digital",
                    published_revision=1,
                )
            )
        await session.flush()
        session.add_all(
            [
                InventoryRow(
                    tenant_id=TENANT, product_id=PRODUCT, on_hand=8, reserved=2, version=1
                ),
                InventoryRow(
                    tenant_id=FOREIGN, product_id=PRODUCT, on_hand=100, reserved=1, version=1
                ),
                ProductDraftRow(
                    tenant_id=TENANT,
                    product_id=PRODUCT,
                    name="PRIVATE_DRAFT_NAME",
                    description="PRIVATE_DRAFT_DESCRIPTION",
                    price_minor=1,
                    currency="CNY",
                    revision=2,
                ),
            ]
        )


async def detail_snapshot(
    factory: async_sessionmaker[AsyncSession],
    product_id: UUID,
    tenant_id: UUID = TENANT,
) -> ProductDetailData:
    tool = GetProductDetailTool(CatalogQueryService(SqlAlchemyCatalogQueryRepository(factory)))
    output = await tool.invoke(
        context=ToolContext(actor=ActorContext(tenant_id, uuid4(), "customer")),
        arguments={"product_id": str(product_id)},
    )
    presentation = project_results(
        (
            ToolSuccess(
                tool_call_id="PRIVATE_DETAIL_CALL",
                tool_name="get_product_detail",
                output=output.model_dump(mode="json"),
            ),
        )
    )
    assert presentation is not None and presentation.blocks[0].kind == "product_detail"
    block = presentation.blocks[0]
    return block.data


async def test_pg_invoke_to_presentation_reads_public_specs_tenant_stock_and_db_time(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_details(session_factory)
    async with session_factory() as session:
        before = await session.scalar(select(func.clock_timestamp()))
    snapshot = await detail_snapshot(session_factory, PRODUCT)
    async with session_factory() as session:
        after = await session.scalar(select(func.clock_timestamp()))
    assert snapshot.specifications == SPECS
    assert snapshot.available == 6 and snapshot.price_minor == 29900
    assert before is not None and after is not None and snapshot.observed_at is not None
    assert before <= snapshot.observed_at <= after
    assert snapshot.observed_at.utcoffset() is not None
    serialized = snapshot.model_dump_json()
    assert "PRIVATE_" not in serialized
    for private_field in ("tenant_id", "customer_id", "on_hand", "reserved", "draft", "version"):
        assert private_field not in snapshot.model_dump()
    foreign = await detail_snapshot(session_factory, PRODUCT, FOREIGN)
    assert foreign.available == 99 and foreign.price_minor == 99900
    assert foreign.name == "其他租户耳机"


async def test_pg_detail_rereads_current_price_stock_and_published_specs(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_details(session_factory)
    previous = await detail_snapshot(session_factory, PRODUCT)
    changed_specs = SPECS.model_copy(update={"battery_hours": 42})
    async with session_factory.begin() as session:
        await session.execute(
            update(ProductRow)
            .where(
                ProductRow.tenant_id == TENANT,
                ProductRow.id == PRODUCT,
            )
            .values(price_minor=36900, specifications=changed_specs.model_dump(mode="json"))
        )
        await session.execute(
            update(InventoryRow)
            .where(
                InventoryRow.tenant_id == TENANT,
                InventoryRow.product_id == PRODUCT,
            )
            .values(on_hand=4, version=2)
        )
    current = await detail_snapshot(session_factory, PRODUCT)
    assert current.price_minor == 36900 and current.available == 2
    assert current.specifications.battery_hours == 42
    assert current.observed_at is not None and previous.observed_at is not None
    assert current.observed_at > previous.observed_at
    assert previous.price_minor == 29900 and previous.available == 6


async def test_pg_material_dimensions_reach_storefront_and_agent_snapshot_without_other_changes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.modules.catalog.adapters.sqlalchemy_storefront import (
        SqlAlchemyStorefrontRepository,
    )

    await seed_details(session_factory)
    before = await detail_snapshot(session_factory, PRODUCT)
    specs = {**SPECS.model_dump(mode="json"), "material": "铝合金与软质耳垫",
             "dimensions": "19 x 17 x 8 cm"}
    async with session_factory.begin() as session:
        await session.execute(update(ProductRow).where(
            ProductRow.tenant_id == TENANT, ProductRow.id == PRODUCT,
        ).values(specifications=specs))
    current = await detail_snapshot(session_factory, PRODUCT)
    public = await SqlAlchemyStorefrontRepository(session_factory).get_product(TENANT, PRODUCT)
    assert public is not None
    assert current.specifications.material == public.specifications.material == specs["material"]
    assert current.specifications.dimensions == specs["dimensions"]
    assert public.specifications.dimensions == specs["dimensions"]
    assert current.specifications.weight_g == before.specifications.weight_g
    assert current.price_minor == before.price_minor and current.available == before.available
    assert before.specifications.material is None and before.specifications.dimensions is None


async def test_pg_legacy_unsourced_and_invalid_specs_stay_unknown_and_missing_stock_is_unknown(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_details(session_factory)
    for product in (UNKNOWN, UNSOURCED, INVALID):
        snapshot = await detail_snapshot(session_factory, product)
        assert snapshot.specifications == ProductSpecifications()
        assert snapshot.available is None and snapshot.observed_at is not None
        assert "PRIVATE_SPEC" not in snapshot.model_dump_json()
    published = await detail_snapshot(session_factory, NO_INVENTORY)
    assert published.specifications == SPECS and published.available is None


async def test_pg_actual_detail_tool_rejects_foreign_only_inactive_and_archived_products(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_details(session_factory)
    tool = GetProductDetailTool(
        CatalogQueryService(SqlAlchemyCatalogQueryRepository(session_factory))
    )
    context = ToolContext(actor=ActorContext(TENANT, uuid4(), "customer"))
    for product in (FOREIGN_ONLY, INACTIVE, uuid4()):
        with pytest.raises(ToolRejectedError) as error:
            await tool.invoke(context=context, arguments={"product_id": str(product)})
        assert error.value.code == "PRODUCT_NOT_FOUND"
    async with session_factory.begin() as session:
        await session.execute(
            update(ProductRow)
            .where(
                ProductRow.tenant_id == TENANT,
                ProductRow.id == PRODUCT,
            )
            .values(is_active=False, archived_at=func.clock_timestamp())
        )
    with pytest.raises(ToolRejectedError) as archived:
        await tool.invoke(context=context, arguments={"product_id": str(PRODUCT)})
    assert archived.value.code == "PRODUCT_NOT_FOUND"
