from dataclasses import replace
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleAction, AfterSaleInput, RefundSnapshot
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import RefundRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.commerce.test_payments import PROVIDER, prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
INSTANT = datetime.fromisoformat("2026-09-12T00:01:02+08:00")
ACCOUNT = "wechatpay-account:" + "a" * 64


@pytest.mark.parametrize("valid", [True, False])
async def test_payment_facts_bound_to_verified_settlement_and_start_replay(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, valid: bool
) -> None:
    purchases, repo, order, product_id = await prepared(factory, service)
    payment = await repo.start(
        scope(MANAGER), order.order_id, uuid4(), PROVIDER, account_key=ACCOUNT
    )
    await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER, account_key="different")
    work = await repo.claim(PROVIDER)
    assert work is not None
    snapshot = ProviderSnapshot(
        "paid",
        work.command.trade_no,
        work.command.amount_minor if valid else work.command.amount_minor + 1,
        "CNY",
        "channel-transaction",
        paid_at=INSTANT,
    )
    await repo.apply(work, snapshot)
    await repo.apply(work, replace(snapshot, paid_at=INSTANT.replace(day=13)))
    async with factory() as session:
        row = await session.get(PaymentRow, (MANAGER.tenant_id, payment.payment_id))
        assert row is not None
        assert row.channel_account_key == ACCOUNT
        assert row.channel_paid_at == (INSTANT if valid else None)
        assert row.state == ("paid" if valid else "review")
    stock = await purchases.inventory(scope(MANAGER), product_id)
    assert stock.on_hand == (3 if valid else 5)


async def test_missing_channel_facts_remain_unknown(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> None:
    _, repo, order, _ = await prepared(factory, service)
    payment = await repo.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    work = await repo.claim(PROVIDER)
    assert work is not None
    await repo.apply(
        work,
        ProviderSnapshot(
            "paid", work.command.trade_no, work.command.amount_minor, "CNY", "legacy-transaction"
        ),
    )
    async with factory() as session:
        row = await session.get(PaymentRow, (MANAGER.tenant_id, payment.payment_id))
        assert row is not None and row.state == "paid"
        assert row.channel_paid_at is None and row.channel_account_key is None


@pytest.mark.parametrize("valid", [True, False])
async def test_refund_acceptance_date_is_atomic_and_not_overwritten_by_replay(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService, valid: bool
) -> None:
    purchases, order, product_id = await paid_order(factory, service)
    repo = PostgresAfterSaleRepository(factory)
    who = scope(MANAGER)
    case = await repo.create(
        who,
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="人工审核"),
        uuid4(),
        PROVIDER,
    )
    await repo.action(
        who,
        case.case_id,
        AfterSaleAction(
            client_request_id=uuid4(), expected_version=1, action="approve", note="确认"
        ),
        uuid4(),
        PROVIDER,
        True,
    )
    stock = await purchases.inventory(who, product_id)
    work = await repo.claim(PROVIDER)
    assert work is not None and await repo.mark_submitted(work)
    cmd = work.command
    snapshot = RefundSnapshot(
        "succeeded",
        cmd.refund_no,
        cmd.trade_no,
        cmd.total_minor,
        cmd.refund_minor if valid else cmd.refund_minor + 1,
        cmd.currency,
        cmd.transaction_id,
        "channel-refund",
        accepted_at=INSTANT,
    )
    await repo.apply(work, snapshot)
    await repo.apply(work, replace(snapshot, accepted_at=INSTANT.replace(day=13)))
    async with factory() as session:
        row = await session.scalar(select(RefundRow).where(RefundRow.id == cmd.refund_id))
        assert row is not None
        assert row.channel_accepted_at == (INSTANT if valid else None)
        assert row.state == ("succeeded" if valid else "review")
    assert (await purchases.inventory(who, product_id)).on_hand == stock.on_hand
