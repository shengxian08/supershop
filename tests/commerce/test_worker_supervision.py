import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest

from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.image_jobs import ImageJobService
from ecommerce_agent.commerce.payment_reviews import PaymentReviewService
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.payments import PaymentProvider, PaymentRepository
from ecommerce_agent.commerce.purchasing import PurchasingService
from ecommerce_agent.commerce.reconciliations import ReconciliationService
from ecommerce_agent.commerce.refund_notification_service import RefundNotificationService
from ecommerce_agent.commerce.refund_reviews import RefundReviewService
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "payment",
        "refund",
        "refund_notification",
        "payment_review",
        "refund_review",
        "trade_bill",
        "reservation_expiry",
        "image",
    ],
)
async def test_each_business_loop_observes_failure_recovery_and_shutdown(
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    recovered = asyncio.Event()

    async def cycle() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("PRIVATE_WORKER_FAILURE")
        recovered.set()
        return False

    repository = Mock(expire=AsyncMock(side_effect=cycle))
    services: dict[
        str,
        PaymentService
        | AfterSaleService
        | RefundNotificationService
        | PaymentReviewService
        | RefundReviewService
        | ReconciliationService,
    ] = {
        "payment": PaymentService(repository, Mock()),
        "refund": AfterSaleService(repository, Mock()),
        "refund_notification": RefundNotificationService(repository, Mock()),
        "payment_review": PaymentReviewService(repository, Mock()),
        "refund_review": RefundReviewService(repository, Mock()),
        "trade_bill": ReconciliationService(repository, Mock()),
    }
    telemetry = OtelTelemetry()
    if kind == "reservation_expiry":
        context = PurchasingService(repository).worker
    elif kind == "image":
        image_service = ImageJobService(
            Mock(expire=AsyncMock(return_value=0)), Mock(), Mock(), Mock(), model="synthetic-image"
        )
        monkeypatch.setattr(image_service, "process_one", cycle)
        context = image_service.workers
    else:
        service = services[kind]
        monkeypatch.setattr(service, "tick", cycle)
        context = service.worker
    try:
        async with context(telemetry=telemetry):
            async with asyncio.timeout(7):
                await recovered.wait()
            output = telemetry.render_metrics().decode()
            assert f'commerce_workers_expected{{slot="0",worker_kind="{kind}"}} 1.0' in output
            assert f'commerce_workers_active{{slot="0",worker_kind="{kind}"}} 1.0' in output
            assert f'event="cycle_failed",slot="0",worker_kind="{kind}"' in output
            assert "PRIVATE" not in output
        output = telemetry.render_metrics().decode()
        assert f'commerce_workers_active{{slot="0",worker_kind="{kind}"}} 0.0' in output
        assert f'commerce_workers_expected{{slot="0",worker_kind="{kind}"}} 0.0' in output
    finally:
        await telemetry.aclose()


@pytest.mark.asyncio
async def test_payment_worker_recovers_after_unexpected_claim_failure() -> None:
    recovered = asyncio.Event()
    calls = 0

    async def claim(provider: str) -> None:
        nonlocal calls
        assert provider == "synthetic-provider"
        calls += 1
        if calls == 1:
            raise RuntimeError("PRIVATE_UNEXPECTED_DATABASE_DETAIL")
        recovered.set()
        return None

    service = PaymentService(
        cast(PaymentRepository, SimpleNamespace(claim=claim)),
        cast(PaymentProvider, SimpleNamespace(key="synthetic-provider")),
    )
    async with service.worker():
        async with asyncio.timeout(3):
            await recovered.wait()
    assert calls == 2
