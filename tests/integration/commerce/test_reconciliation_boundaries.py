"""Report pagination, immutability and lock-wait boundary checks in real PostgreSQL."""

import asyncio
from dataclasses import replace
from datetime import datetime, time, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payments import ProviderSnapshot
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope, scope
from ecommerce_agent.commerce.reconciliations import SHANGHAI, SubmitReconciliation
from ecommerce_agent.commerce.trade_bills import BillEntry, BillError, TradeBill
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.reconciliation_models import (
    ReconciliationEntryRow,
    ReconciliationRow,
)
from ecommerce_agent.infrastructure.database.reconciliations import PostgresReconciliationRepository
from tests.integration.commerce.test_payments import prepared
from tests.integration.commerce.test_reconciliations import repository, submitted
from tests.integration.modules.catalog.test_catalog_management import (
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_immutable_snapshot_entry_cursor_and_unknown_local(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, body, detail = await submitted(factory)
    work = await repo.claim()
    assert work is not None
    instant = datetime.combine(body.bill_date, time(1), SHANGHAI)
    entries = tuple(
        BillEntry(
            "payment",
            uuid4().hex,
            str(index + 1),
            None,
            None,
            instant,
            100,
            1,
            "CNY",
            None,
            "NATIVE",
            "app",
        )
        for index in range(25)
    )
    await repo.complete(work, TradeBill(body.bill_date, entries, "a" * 64, "b" * 40))
    report = await repo.get(scope(MANAGER), detail.report.reconciliation_id)
    assert report.report.total_count == report.report.difference_count == 25
    first = await repo.entries(scope(MANAGER), report.report.reconciliation_id)
    assert len(first.items) == 20 and first.next_cursor == 20 and first.has_more
    second = await repo.entries(scope(MANAGER), report.report.reconciliation_id, cursor=20)
    assert [item.ordinal for item in second.items] == list(range(21, 26))
    assert second.next_cursor is None and not second.has_more
    assert all(item.issue == "missing_local" and item.payment_id is None for item in first.items)
    fresh = repository(factory)
    assert await fresh.get(scope(MANAGER), report.report.reconciliation_id) == report
    await fresh.complete(work, TradeBill(body.bill_date, (), None, None, True))
    assert await fresh.get(scope(MANAGER), report.report.reconciliation_id) == report
    for who in (scope(FOREIGN), PurchaseScope(MANAGER.tenant_id, MANAGER.customer_id, "different")):
        with pytest.raises(PurchaseError):
            await fresh.entries(who, report.report.reconciliation_id)


async def test_later_business_change_does_not_recompute_history(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    _, payments, order, _ = await prepared(factory, service)
    repo, body, detail = await submitted(factory)
    instant = datetime.combine(body.bill_date, time(1), SHANGHAI)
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
    work = await repo.claim()
    assert work is not None
    entry = BillEntry(
        "payment",
        payment.payment_id.hex,
        "transaction",
        None,
        None,
        instant,
        200,
        0,
        "CNY",
        None,
        "NATIVE",
        "app",
    )
    await repo.complete(work, TradeBill(body.bill_date, (entry,), "a" * 64, "b" * 40))
    before = await repo.entries(scope(MANAGER), detail.report.reconciliation_id, "all")
    assert before.items[0].issue == "matched"
    async with factory.begin() as session:
        await session.execute(update(PaymentRow).values(amount_minor=201, state="review"))
    assert (
        await repository(factory).entries(scope(MANAGER), detail.report.reconciliation_id, "all")
        == before
    )


@pytest.mark.parametrize("changed", ["customer", "subject", "day", "lease", "provider"])
async def test_forged_work_cannot_finish_or_cancel(
    factory: async_sessionmaker[AsyncSession],
    changed: str,
) -> None:
    repo, body, detail = await submitted(factory)
    work = await repo.claim()
    assert work is not None
    forged = (
        replace(work, actor=replace(work.actor, customer_id=uuid4()))
        if changed == "customer"
        else (
            replace(work, actor=replace(work.actor, subject="forged"))
            if changed == "subject"
            else (
                replace(work, bill_date=work.bill_date - timedelta(days=1))
                if changed == "day"
                else (
                    replace(work, lease=uuid4())
                    if changed == "lease"
                    else replace(work, provider_key="forged")
                )
            )
        )
    )
    await repo.complete(forged, TradeBill(body.bill_date, (), None, None, True))
    await repo.fail(forged, "BILL_UNAVAILABLE")
    assert (
        await repo.get(scope(MANAGER), detail.report.reconciliation_id)
    ).report.state == "running"


async def test_lease_expired_during_membership_lock_wait_cannot_save(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, body, detail = await submitted(factory)
    work = await repo.claim()
    assert work is not None
    async with factory.begin() as session:
        await session.execute(
            update(ReconciliationRow).values(
                lease_until=func.clock_timestamp() + timedelta(seconds=0.3)
            )
        )
    async with factory.begin() as blocker:
        await blocker.get(
            CatalogMembershipRow,
            (MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject),
            with_for_update=True,
        )
        task = asyncio.create_task(
            repo.complete(work, TradeBill(body.bill_date, (), None, None, True))
        )
        await asyncio.sleep(0.5)
        assert not task.done()
    await task
    result = await repo.get(scope(MANAGER), detail.report.reconciliation_id)
    assert result.report.state == "running" and result.snapshot_at is None
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(ReconciliationEntryRow)) == 0


async def test_current_binding_change_cancels_instead_of_executing_old_account(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, body, detail = await submitted(factory)
    work = await repo.claim()
    assert work is not None
    changed = PostgresReconciliationRepository(
        factory, tenant_id=MANAGER.tenant_id, provider_key="changed", account_key="account"
    )
    await changed.complete(work, TradeBill(body.bill_date, (), None, None, True))
    assert (
        await repo.get(scope(MANAGER), detail.report.reconciliation_id)
    ).report.state == "cancelled"


async def test_input_date_and_entry_capacity_fail_without_partial_rows(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = repository(factory)
    config = await repo.config(scope(MANAGER))
    with pytest.raises(BillError) as invalid:
        await repo.submit(
            scope(MANAGER),
            SubmitReconciliation(
                client_request_id=uuid4(),
                bill_date=config.max_bill_date + timedelta(days=1),
                reason="daily",
            ),
            uuid4(),
        )
    assert invalid.value.code == "BILL_INVALID"
    repo, body, detail = await submitted(factory)
    work = await repo.claim()
    assert work is not None
    entry = BillEntry(
        "payment",
        uuid4().hex,
        "transaction",
        None,
        None,
        datetime.combine(body.bill_date, time(1), SHANGHAI),
        1,
        0,
        "CNY",
        None,
        "NATIVE",
        "app",
    )
    with pytest.raises(BillError) as too_large:
        await repo.complete(work, TradeBill(body.bill_date, (entry,) * 20_001, "a" * 64, "b" * 40))
    assert too_large.value.code == "BILL_TOO_LARGE"
    await repo.fail(work, too_large.value.code)
    report = await repo.get(scope(MANAGER), detail.report.reconciliation_id)
    assert report.report.state == "failed" and report.sha256 is None and report.snapshot_at is None
    assert not (await repo.entries(scope(MANAGER), detail.report.reconciliation_id)).items


async def test_worker_never_cancels_other_tenant_jobs(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    owner, body, detail = await submitted(factory)
    foreign = PostgresReconciliationRepository(
        factory,
        tenant_id=FOREIGN.tenant_id,
        provider_key="foreign-provider",
        account_key="foreign-account",
    )
    foreign_body = body.model_copy(update={"client_request_id": uuid4()})
    foreign_detail = await foreign.submit(scope(FOREIGN), foreign_body, uuid4())
    foreign_work = await foreign.claim()
    assert foreign_work is not None and foreign_work.actor.tenant_id == FOREIGN.tenant_id
    original = await owner.get(scope(MANAGER), detail.report.reconciliation_id)
    assert original.report.state == "queued" and original.report.failure_code is None
    assert await PostgresReconciliationRepository(factory).claim() is None
    still_owned = await foreign.get(scope(FOREIGN), foreign_detail.report.reconciliation_id)
    assert still_owned.report.state == "running"
    assert (
        await owner.get(scope(MANAGER), detail.report.reconciliation_id)
    ).report.state == "queued"
