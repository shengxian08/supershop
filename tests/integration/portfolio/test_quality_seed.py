import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.models import OrderRow
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER_ID, PORTFOLIO_TENANT_ID
from ecommerce_agent.portfolio.seed import ensure_base_anchors

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_quality_seed_is_repeatable_and_supplies_real_refund_states(
    migrated_postgres_url: str,
) -> None:
    from ecommerce_agent.portfolio.quality_seed import seed_quality_fixtures

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        await ensure_base_anchors(factory)
        await seed_quality_fixtures(factory)
        await seed_quality_fixtures(factory)
        async with factory() as session:
            cases = tuple(await session.scalars(
                select(AfterSaleRow).where(AfterSaleRow.tenant_id == PORTFOLIO_TENANT_ID)
            ))
            assert {case.status for case in cases} >= {
                "return_required", "refund_processing", "refunded",
            }
            assert all(case.customer_id == PORTFOLIO_CUSTOMER_ID for case in cases)
            refunds = tuple(await session.scalars(
                select(RefundRow).where(RefundRow.tenant_id == PORTFOLIO_TENANT_ID)
            ))
            assert {refund.state for refund in refunds} >= {"processing", "succeeded"}
            unrelated = await session.scalar(select(OrderRow).where(
                OrderRow.tenant_id == PORTFOLIO_TENANT_ID,
                OrderRow.order_no == "QUALITY-FOREIGN-ORDER",
            ))
            assert unrelated is not None and unrelated.customer_id != PORTFOLIO_CUSTOMER_ID
    finally:
        await engine.dispose()
