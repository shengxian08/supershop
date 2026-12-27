import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.payments import PaymentCommand, PaymentNotification, ProviderSnapshot
from ecommerce_agent.commerce.purchasing import scope
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from tests.integration.commerce.test_payments import PROVIDER, prepared
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_unexpected_create_error_keeps_lease_then_queries_original_without_resubmitting(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    purchases, repository, order, product = await prepared(factory, service)
    original_stock = await purchases.inventory(scope(MANAGER), product)
    payment = await repository.start(scope(MANAGER), order.order_id, uuid4(), PROVIDER)
    entered = asyncio.Event()
    created: list[PaymentCommand] = []
    queried: list[PaymentCommand] = []

    class Provider:
        key = PROVIDER

        async def create(self, command: PaymentCommand) -> ProviderSnapshot:
            created.append(command)
            entered.set()
            raise RuntimeError("PRIVATE_UNKNOWN_CREATE_RESPONSE")

        async def query(self, command: PaymentCommand) -> ProviderSnapshot:
            queried.append(command)
            return ProviderSnapshot(
                "paid",
                command.trade_no,
                command.amount_minor,
                command.currency,
                "synthetic-transaction",
            )

        async def close(self, command: PaymentCommand) -> ProviderSnapshot:
            raise AssertionError("Must not close this payment")

        def notification(self, raw: bytes, headers: list[tuple[str, str]]) -> PaymentNotification:
            raise AssertionError("No notification in this recovery test")

    telemetry = OtelTelemetry()
    worker = PaymentService(repository, Provider())
    try:
        async with worker.worker(telemetry=telemetry):
            async with asyncio.timeout(5):
                await entered.wait()
            assert await repository.claim(PROVIDER) is None
            assert len(created) == 1 and not queried
            async with factory.begin() as session:
                row = await session.get(PaymentRow, (MANAGER.tenant_id, payment.payment_id))
                assert row is not None and row.submitted_at is not None and row.lease is not None
                # Advance only this test record's lease instead of waiting 45 seconds.
                await session.execute(
                    update(PaymentRow)
                    .where(PaymentRow.id == payment.payment_id)
                    .values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
                )
            async with asyncio.timeout(5):
                while (
                    await repository.get(scope(MANAGER), order.order_id, PROVIDER)
                ).state != "paid":
                    await asyncio.sleep(0.02)
            assert created == queried and len(created) == 1
            stock = await purchases.inventory(scope(MANAGER), product)
            assert stock.on_hand == original_stock.on_hand - 2 and stock.reserved == 0
            assert not await worker.tick()
            assert await purchases.inventory(scope(MANAGER), product) == stock
        output = telemetry.render_metrics().decode()
        assert (
            'commerce_worker_events_total{event="cycle_failed",slot="0",worker_kind="payment"} 1.0'
            in output
        )
        assert "PRIVATE" not in output
    finally:
        await telemetry.aclose()
