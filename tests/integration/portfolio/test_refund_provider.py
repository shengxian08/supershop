"""Durable simulated refund observations and the real approval/settlement flow."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import (
    AfterSaleAction,
    AfterSaleInput,
    AfterSaleReceipt,
    RefundCommand,
    RefundError,
    RefundSnapshot,
)
from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.aftersales_models import RefundRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.portfolio_refund_models import (
    PortfolioSyntheticRefundRow,
)
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryEventRow
from ecommerce_agent.infrastructure.database.session import DatabaseOptions, build_async_engine
from ecommerce_agent.portfolio.providers import SyntheticRefundProvider
from tests.integration.commerce.test_fulfillment import paid_order
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_query_requires_committed_submit_and_survives_new_provider(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    command = RefundCommand(uuid4(), uuid4(), "synthetic-original", 42900, 42900, "CNY")
    provider = SyntheticRefundProvider(factory)
    missing = await provider.query(command)
    assert missing.state == "missing"
    assert (missing.refund_no, missing.trade_no) == (command.refund_no, command.trade_no)
    first = await provider.submit(command)
    assert first.state == "succeeded" and first.accepted_at is not None
    assert await provider.submit(command) == first
    assert await SyntheticRefundProvider(factory).query(command) == first
    engine = build_async_engine(
        DatabaseOptions(url=factory.kw["bind"].url.render_as_string(hide_password=False))
    )
    try:
        restarted = SyntheticRefundProvider(async_sessionmaker(engine, expire_on_commit=False))
        assert await restarted.query(command) == first
    finally:
        await engine.dispose()


@pytest.mark.parametrize("field", ["payment_id", "transaction_id", "total_minor", "currency"])
async def test_same_refund_id_cannot_be_rebound(
    factory: async_sessionmaker[AsyncSession],
    field: str,
) -> None:
    command = RefundCommand(uuid4(), uuid4(), "original-binding", 42900, 42900, "CNY")
    provider = SyntheticRefundProvider(factory)
    original = await provider.submit(command)
    forged = (
        replace(command, payment_id=uuid4())
        if field == "payment_id"
        else replace(command, transaction_id="other-binding")
        if field == "transaction_id"
        else replace(command, total_minor=100, refund_minor=100)
        if field == "total_minor"
        else replace(command, currency="USD")
    )
    for action in (provider.query, provider.submit):
        with pytest.raises(RefundError) as error:
            await action(forged)
        assert error.value.code == "REFUND_VERIFICATION_FAILED"
    assert await provider.query(command) == original


async def test_concurrent_submissions_observe_one_channel_result(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    command = RefundCommand(uuid4(), uuid4(), "concurrent-original", 42900, 42900, "CNY")
    results = await asyncio.gather(
        *(SyntheticRefundProvider(factory).submit(command) for _ in range(8))
    )
    assert all(result == results[0] for result in results)
    assert await SyntheticRefundProvider(factory).query(command) == results[0]
    async with factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(PortfolioSyntheticRefundRow)
                .where(PortfolioSyntheticRefundRow.refund_id == command.refund_id)
            )
            == 1
        )


async def approve(
    factory: async_sessionmaker[AsyncSession], service: CatalogManagementService
) -> tuple[PostgresAfterSaleRepository, AfterSaleReceipt, AfterSaleAction]:
    _, order, _ = await paid_order(factory, service)
    async with factory.begin() as session:
        await session.execute(
            update(PaymentRow)
            .where(
                PaymentRow.tenant_id == MANAGER.tenant_id,
                PaymentRow.order_id == order.order_id,
            )
            .values(provider_key=SyntheticRefundProvider.key)
        )
    repo = PostgresAfterSaleRepository(factory)
    created = await repo.create(
        scope(MANAGER),
        order.order_id,
        AfterSaleInput(client_request_id=uuid4(), reason="synthetic refund"),
        uuid4(),
        SyntheticRefundProvider.key,
    )
    body = AfterSaleAction(
        client_request_id=uuid4(),
        expected_version=created.version,
        action="approve",
        note="approved synthetic refund",
    )
    approved = await repo.action(
        scope(MANAGER), created.case_id, body, uuid4(), SyntheticRefundProvider.key, True
    )
    return repo, approved, body


@pytest.mark.parametrize("interruption", ["none", "before_submit", "after_submit", "old_review"])
async def test_approval_and_interruption_recovery_preserve_original_refund(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    interruption: str,
) -> None:
    repo, approved, body = await approve(factory, service)
    refund_id = approved.result.case.refund_id
    assert refund_id is not None
    if interruption != "none":
        work = await repo.claim(SyntheticRefundProvider.key)
        assert work is not None
        if interruption == "old_review":
            # The old provider claimed success on the first pre-submit query.
            command = work.command
            await repo.apply(
                work,
                RefundSnapshot(
                    "succeeded",
                    command.refund_no,
                    command.trade_no,
                    command.total_minor,
                    command.refund_minor,
                    command.currency,
                    command.transaction_id,
                    "old-synthetic-result",
                ),
            )
            review = (await repo.get(scope(MANAGER), approved.case_id)).case
            assert review.status == "review"
            await repo.action(
                scope(MANAGER),
                review.case_id,
                AfterSaleAction(
                    client_request_id=uuid4(),
                    expected_version=review.version,
                    action="resume_refund",
                    note="resume original after provider repair",
                ),
                uuid4(),
                SyntheticRefundProvider.key,
                True,
            )
        else:
            assert await repo.mark_submitted(work)
            provider = SyntheticRefundProvider(factory)
            if interruption == "after_submit":
                await provider.submit(work.command)
            else:
                assert (await provider.query(work.command)).state == "missing"
            async with factory.begin() as session:
                await session.execute(
                    update(RefundRow)
                    .where(RefundRow.id == refund_id)
                    .values(lease_until=func.clock_timestamp() - timedelta(seconds=1))
                )
    provider = SyntheticRefundProvider(factory)
    worker = AfterSaleService(repo, provider)
    assert await worker.tick()
    current = (await repo.get(scope(MANAGER), approved.case_id)).case
    assert (current.status, current.order_status, current.refund_state) == (
        "refunded",
        "refunded",
        "succeeded",
    )
    assert (
        current.refund_id == refund_id and current.amount_minor == approved.result.case.amount_minor
    )
    assert current.failure_code is None
    assert (
        await repo.action(
            scope(MANAGER), approved.case_id, body, uuid4(), SyntheticRefundProvider.key, True
        )
        == approved
    )
    assert not await worker.tick()
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(RefundRow)) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(PortfolioSyntheticRefundRow)
                .where(PortfolioSyntheticRefundRow.refund_id == refund_id)
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InventoryEventRow)
                .where(InventoryEventRow.operation == "return")
            )
            == 1
        )
