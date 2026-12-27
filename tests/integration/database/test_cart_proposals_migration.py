import pytest
from alembic import command as migrations
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ecommerce_agent.commerce.cart_proposals import CartProposalInput
from ecommerce_agent.commerce.purchasing import CartChange, PurchaseScope
from ecommerce_agent.demo.fixtures import DEMO_CUSTOMER, DEMO_PRODUCT, DEMO_TENANT_A
from ecommerce_agent.demo.seed import seed_demo_tenant
from ecommerce_agent.infrastructure.database.cart_proposals import PostgresCartProposalRepository
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from tests.integration.operations.test_checkpoint_roundtrip import database

__all__ = ["database"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_legacy_cart_survives_upgrade_and_proposal_table_roundtrip(
    database: tuple[str, str],
) -> None:
    from uuid import uuid4

    url, _ = database
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    engine = create_async_engine(url)
    try:
        factory = async_sessionmaker(engine)
        await seed_demo_tenant(factory, DEMO_TENANT_A)
        who = PurchaseScope(DEMO_TENANT_A, DEMO_CUSTOMER, "legacy-customer")
        purchasing = PostgresPurchasingRepository(factory)
        original = await purchasing.change_cart(
            who,
            CartChange(
                client_request_id=uuid4(),
                expected_version=0,
                product_id=DEMO_PRODUCT,
                quantity=1,
            ),
            uuid4(),
        )
        # Seed at head, then exercise legacy schema migrations using static SQL only.
        await owned_thread(migrations.downgrade, config, "20260913_0030")
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT sum(quantity) FROM purchase_cart_items")) == 1
            )
        await owned_thread(migrations.upgrade, config, "head")
        assert await purchasing.cart(who) == original
        proposals = PostgresCartProposalRepository(factory)
        proposal = await proposals.propose(
            who,
            uuid4(),
            uuid4(),
            CartProposalInput(product_id=DEMO_PRODUCT, quantity=2),
        )
        confirmed = await proposals.confirm(who, proposal.proposal_id, proposal.digest)
        assert confirmed.status == "applied"
        current = await purchasing.cart(who)
        await owned_thread(migrations.downgrade, config, "20260913_0030")
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT sum(quantity) FROM purchase_cart_items")) == 2
            )
        await owned_thread(migrations.upgrade, config, "head")
        assert await purchasing.cart(who) == current
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM cart_proposals")) == 0
        await owned_thread(migrations.check, config)
    finally:
        await engine.dispose()
