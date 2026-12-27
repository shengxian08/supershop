"""Mixed payment/refund accounting and concurrent request/worker admission."""

import asyncio
from datetime import datetime, time
from typing import Literal
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import AfterSaleAction, AfterSaleInput, RefundSnapshot
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.commerce.reconciliations import SHANGHAI, SubmitReconciliation
from ecommerce_agent.commerce.trade_bills import BillEntry, TradeBill
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from tests.integration.commerce.test_payments import prepared
from tests.integration.commerce.test_reconciliations import repository
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("historical", ["SUCCESS", "PROCESSING"])
async def test_mixed_day_keeps_payment_refund_amounts_and_later_refund_success(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    historical: Literal["SUCCESS", "PROCESSING"],
) -> None:
    purchases, payments, order, product_id = await prepared(factory, service)
    repo = repository(factory)
    day = (await repo.config(scope(MANAGER))).max_bill_date
    instant = datetime.combine(day, time(12), SHANGHAI)
    payment = await payments.start(
        scope(MANAGER), order.order_id, uuid4(), "provider", account_key="account"
    )
    payment_work = await payments.claim("provider")
    assert payment_work is not None
    await payments.apply(
        payment_work,
        ProviderSnapshot(
            "paid", payment.payment_id.hex, 200, "CNY", "transaction", paid_at=instant
        ),
    )
    aftersales = PostgresAfterSaleRepository(factory)
    case = await aftersales.create(
        scope(MANAGER),
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="人工审核整单售后"),
        uuid4(),
        "provider",
    )
    await aftersales.action(
        scope(MANAGER),
        case.case_id,
        AfterSaleAction(
            client_request_id=uuid4(), expected_version=case.version, action="approve", note="确认"
        ),
        uuid4(),
        "provider",
        True,
    )
    refund_work = await aftersales.claim("provider")
    assert refund_work is not None and await aftersales.mark_submitted(refund_work)
    command = refund_work.command
    await aftersales.apply(
        refund_work,
        RefundSnapshot(
            "succeeded",
            command.refund_no,
            command.trade_no,
            200,
            200,
            "CNY",
            command.transaction_id,
            "refund-channel",
            accepted_at=instant,
        ),
    )
    stock = await purchases.inventory(scope(MANAGER), product_id)
    report = await repo.submit(
        scope(MANAGER),
        SubmitReconciliation(client_request_id=uuid4(), bill_date=day, reason="核对支付及退款"),
        uuid4(),
    )
    work = await repo.claim()
    assert work is not None
    rows = (
        BillEntry(
            "payment",
            command.trade_no,
            command.transaction_id,
            None,
            None,
            instant,
            200,
            1,
            "CNY",
            None,
            "NATIVE",
            "app",
        ),
        BillEntry(
            "refund",
            command.trade_no,
            command.transaction_id,
            command.refund_no,
            "refund-channel",
            instant,
            200,
            -1,
            "CNY",
            historical,
            "NATIVE",
            "app",
        ),
    )
    await repo.complete(work, TradeBill(day, rows, "a" * 64, "b" * 40))
    result = await repo.get(scope(MANAGER), report.report.reconciliation_id)
    assert result.report.outcome == "balanced" and result.report.matched_count == 2
    assert result.report.bill_payment_minor == result.report.local_payment_minor == 200
    assert result.report.bill_refund_minor == result.report.local_refund_minor == 200
    entries = await repo.entries(scope(MANAGER), report.report.reconciliation_id, "all")
    assert entries.items[1].fee_minor == -1 and entries.items[1].local_state == "succeeded"
    assert entries.items[1].channel_state == historical
    assert (await purchases.order(scope(MANAGER), order.order_id)).status == "refunded"
    assert (await purchases.inventory(scope(MANAGER), product_id)).on_hand == stock.on_hand


async def test_concurrent_same_request_and_worker_claim_are_single_effect(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = repository(factory)
    body = SubmitReconciliation(
        client_request_id=uuid4(),
        bill_date=(await repo.config(scope(MANAGER))).max_bill_date,
        reason="并发恢复",
    )
    reports = await asyncio.gather(
        *(repository(factory).submit(scope(MANAGER), body, uuid4()) for _ in range(8))
    )
    assert len({report.report.reconciliation_id for report in reports}) == 1
    works = await asyncio.gather(*(repository(factory).claim() for _ in range(4)))
    assert sum(work is not None for work in works) == 1
    work = next(work for work in works if work is not None)
    await repo.complete(work, TradeBill(body.bill_date, (), None, None, True))
    assert (await repo.recover(scope(MANAGER), body.client_request_id)).report.state == "succeeded"
