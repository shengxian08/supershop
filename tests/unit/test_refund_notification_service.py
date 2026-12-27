import asyncio
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.aftersales import (
    RefundCommand,
    RefundError,
    RefundSnapshot,
    RefundWork,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.commerce.refund_notification_service import (
    RefundNotificationProvider,
    RefundNotificationService,
)
from ecommerce_agent.commerce.refund_notifications import (
    RefundNotificationRepository,
    RefundNotificationWork,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["missing", "processing", "succeeded", "timeout", "error", "storage"]
)
async def test_notification_worker_only_queries_original_refund(scenario: str) -> None:
    command = RefundCommand(uuid4(), uuid4(), "transaction", 100, 100, "CNY")
    tenant = uuid4()
    work = RefundNotificationWork(
        uuid4(),
        "configured",
        RefundWork(
            command,
            tenant,
            uuid4(),
            uuid4(),
            uuid4(),
            True,
            PurchaseScope(tenant, uuid4(), "merchant"),
        ),
    )
    repository = AsyncMock(spec=RefundNotificationRepository)
    repository.claim.return_value = work
    provider = AsyncMock(spec=RefundNotificationProvider)
    provider.key = "configured"
    snapshot = RefundSnapshot("missing", command.refund_no, command.trade_no)
    if scenario in ("processing", "succeeded"):
        snapshot = RefundSnapshot(
            "processing" if scenario == "processing" else "succeeded",
            command.refund_no,
            command.trade_no,
            100,
            100,
            "CNY",
            "transaction",
            "refund",
        )
    provider.query.return_value = snapshot
    if scenario == "timeout":

        async def delayed(_: RefundCommand) -> RefundSnapshot:
            await asyncio.sleep(1)
            return snapshot

        provider.query.side_effect = delayed
    elif scenario == "error":
        provider.query.side_effect = RefundError("REFUND_VERIFICATION_FAILED")
    elif scenario == "storage":
        repository.apply.side_effect = PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
    service = RefundNotificationService(
        cast(RefundNotificationRepository, repository),
        cast(RefundNotificationProvider, provider),
        deadline_seconds=0.01 if scenario == "timeout" else 20,
    )
    assert await service.tick()
    provider.query.assert_awaited_once_with(command)
    provider.submit.assert_not_awaited()
    if scenario in ("error", "timeout", "storage"):
        repository.fail.assert_awaited_once_with(
            work,
            {
                "error": "REFUND_VERIFICATION_FAILED",
                "timeout": "REFUND_UNAVAILABLE",
                "storage": "REFUND_STORAGE_UNAVAILABLE",
            }[scenario],
        )
    else:
        repository.apply.assert_awaited_once_with(work, snapshot)
        repository.fail.assert_not_awaited()


@pytest.mark.parametrize("deadline", [0, -1, 21, float("nan")])
def test_notification_deadline_fits_lease(deadline: float) -> None:
    with pytest.raises(ValueError):
        RefundNotificationService(
            cast(RefundNotificationRepository, AsyncMock()),
            cast(RefundNotificationProvider, AsyncMock()),
            deadline_seconds=deadline,
        )
