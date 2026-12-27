"""Worker deadlines and unknown-outcome recovery preserve the original command."""

import asyncio
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.aftersales import (
    AfterSaleRepository,
    RefundCommand,
    RefundError,
    RefundProvider,
    RefundSnapshot,
    RefundWork,
)
from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.purchasing import PurchaseScope


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["missing", "processing", "bad_missing", "revoked", "timeout", "unknown"]
)
async def test_refund_worker_queries_before_original_submit(scenario: str) -> None:
    command = RefundCommand(uuid4(), uuid4(), "transaction", 100, 100, "CNY")
    work = RefundWork(
        command,
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        False,
        PurchaseScope(uuid4(), uuid4(), "merchant"),
    )
    repository = AsyncMock(spec=AfterSaleRepository)
    repository.claim.return_value = work
    repository.mark_submitted.return_value = scenario != "revoked"
    provider = AsyncMock(spec=RefundProvider)
    provider.key = "configured"
    snapshot = RefundSnapshot(
        "processing", command.refund_no, command.trade_no, 100, 100, "CNY", "transaction", "refund"
    )
    provider.query.return_value = (
        snapshot
        if scenario == "processing"
        else RefundSnapshot(
            "missing",
            uuid4().hex if scenario == "bad_missing" else command.refund_no,
            command.trade_no,
        )
    )
    provider.submit.return_value = snapshot
    if scenario == "timeout":

        async def delayed(_: RefundCommand) -> RefundSnapshot:
            await asyncio.sleep(1)
            return snapshot

        provider.query.side_effect = delayed
    if scenario == "unknown":
        provider.submit.side_effect = RefundError("REFUND_UNAVAILABLE")
    service = AfterSaleService(
        cast(AfterSaleRepository, repository),
        cast(RefundProvider, provider),
        deadline_seconds=0.01 if scenario == "timeout" else 20,
    )
    assert await service.tick()
    provider.query.assert_awaited_once_with(command)
    if scenario in ("bad_missing", "processing", "timeout", "revoked"):
        provider.submit.assert_not_awaited()
    else:
        provider.submit.assert_awaited_once_with(command)
    if scenario in ("unknown", "timeout", "bad_missing"):
        repository.fail.assert_awaited_once_with(
            work,
            "REFUND_VERIFICATION_FAILED" if scenario == "bad_missing" else "REFUND_UNAVAILABLE",
        )
    elif scenario != "revoked":
        repository.apply.assert_awaited_once_with(work, snapshot)


@pytest.mark.asyncio
async def test_unconfigured_refunds_keep_repository_available() -> None:
    repository = AsyncMock(spec=AfterSaleRepository)
    service = AfterSaleService(cast(AfterSaleRepository, repository), None)
    assert service.provider_key is None and not await service.tick()
    repository.claim.assert_not_awaited()


@pytest.mark.parametrize("deadline", [0, -1, 31, float("nan")])
def test_refund_deadline_must_fit_lease(deadline: float) -> None:
    with pytest.raises(ValueError):
        AfterSaleService(cast(AfterSaleRepository, AsyncMock()), None, deadline_seconds=deadline)
