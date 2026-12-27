"""Isolated PostgreSQL tests for durable bill snapshots and authorization."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.commerce.reconciliations import ReconciliationDetail, SubmitReconciliation
from ecommerce_agent.commerce.trade_bills import BillError, TradeBill
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from ecommerce_agent.infrastructure.database.reconciliation_models import ReconciliationRow
from ecommerce_agent.infrastructure.database.reconciliations import PostgresReconciliationRepository
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
)

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def repository(factory: async_sessionmaker[AsyncSession]) -> PostgresReconciliationRepository:
    return PostgresReconciliationRepository(
        factory, tenant_id=MANAGER.tenant_id, provider_key="provider", account_key="account"
    )


async def submitted(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[PostgresReconciliationRepository, SubmitReconciliation, ReconciliationDetail]:
    repo = repository(factory)
    config = await repo.config(scope(MANAGER))
    body = SubmitReconciliation(
        client_request_id=uuid4(), bill_date=config.max_bill_date, reason="daily check"
    )
    detail = await repo.submit(scope(MANAGER), body, uuid4())
    return repo, body, detail


async def test_durable_replay_precedes_disabled_config_and_conflicts(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, body, detail = await submitted(factory)
    disabled = PostgresReconciliationRepository(factory)
    assert not (await disabled.config(scope(MANAGER))).enabled
    assert await disabled.submit(scope(MANAGER), body, uuid4()) == detail
    assert await disabled.recover(scope(MANAGER), body.client_request_id) == detail
    with pytest.raises(BillError) as error:
        await repo.submit(scope(MANAGER), body.model_copy(update={"reason": "changed"}), uuid4())
    assert error.value.code == "BILL_CONFLICT"
    for actor in (EDITOR, FOREIGN):
        with pytest.raises(PurchaseError):
            await repo.recover(scope(actor), body.client_request_id)


async def test_atomic_snapshot_restart_forged_work_and_active_capacity(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, body, detail = await submitted(factory)
    with pytest.raises(BillError) as error:
        await repo.submit(
            scope(MANAGER), body.model_copy(update={"client_request_id": uuid4()}), uuid4()
        )
    assert error.value.code == "BILL_CONFLICT"
    fresh = repository(factory)
    work = await fresh.claim()
    assert work is not None and await repo.claim() is None
    bill = TradeBill(body.bill_date, (), None, None, True)
    await fresh.complete(replace(work, account_key="forged"), bill)
    await fresh.fail(replace(work, request_fingerprint="0" * 64), "BILL_UNAVAILABLE")
    assert (
        await repo.get(scope(MANAGER), detail.report.reconciliation_id)
    ).report.state == "running"
    await fresh.complete(work, bill)
    result = await repo.recover(scope(MANAGER), body.client_request_id)
    assert result.report.outcome == "no_statement" and result.snapshot_at is not None
    assert (await repo.entries(scope(MANAGER), detail.report.reconciliation_id)).items == ()
    await fresh.fail(work, "BILL_UNAVAILABLE")
    assert await repo.recover(scope(MANAGER), body.client_request_id) == result


async def test_expiry_retry_bound_and_revocation_cancel(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    repo, body, _detail = await submitted(factory)
    for _ in range(3):
        work = await repo.claim()
        assert work is not None
        async with factory.begin() as session:
            await session.execute(
                update(ReconciliationRow).values(
                    lease_until=func.clock_timestamp() - timedelta(seconds=1)
                )
            )
    assert await repo.claim() is None
    assert (
        await repo.recover(scope(MANAGER), body.client_request_id)
    ).report.failure_code == "BILL_UNAVAILABLE"
    async with factory.begin() as session:
        await session.execute(
            update(ReconciliationRow).values(
                created_at=func.clock_timestamp() - timedelta(seconds=301)
            )
        )
    next_body = body.model_copy(update={"client_request_id": uuid4()})
    second = await repo.submit(scope(MANAGER), next_body, uuid4())
    work = await repo.claim()
    assert work is not None
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(CatalogMembershipRow.customer_id == MANAGER.customer_id)
            .values(is_active=False)
        )
    await repo.complete(work, TradeBill(body.bill_date, (), None, None, True))
    async with factory() as session:
        row = await session.scalar(
            select(ReconciliationRow).where(ReconciliationRow.id == second.report.reconciliation_id)
        )
        assert row is not None and row.state == "cancelled" and row.snapshot_at is None
