from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.payments import (
    PaymentCommand,
    PaymentError,
    PaymentWork,
    ProviderSnapshot,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    ["create", "cancel_paid", "unknown", "missing_retry", "cancel_before_create", "recover_open"],
)
async def test_payment_worker_uses_channel_result_and_keeps_unknown_work(scenario: str) -> None:
    from ecommerce_agent.commerce.payment_service import PaymentService

    command = PaymentCommand(uuid4(), 100, "CNY", "商品", datetime.now(UTC) + timedelta(minutes=15))
    work = PaymentWork(
        command,
        uuid4(),
        uuid4(),
        uuid4(),
        scenario.startswith("cancel"),
        scenario not in {"create", "cancel_before_create"},
    )
    repo = AsyncMock()
    repo.claim.return_value = work
    repo.mark_submitted.return_value = True
    provider = AsyncMock()
    provider.key = "wechatpay:test"
    provider.create.return_value = ProviderSnapshot(
        "open", command.trade_no, code_url="weixin://wxpay/bizpayurl?pr=test"
    )
    provider.query.return_value = ProviderSnapshot("open", command.trade_no, 100, "CNY")
    provider.close.return_value = ProviderSnapshot("paid", command.trade_no, 100, "CNY", "paid001")
    if scenario == "unknown":
        provider.query.side_effect = PaymentError("PAYMENT_UNAVAILABLE")
    if scenario == "missing_retry":
        provider.query.return_value = ProviderSnapshot("missing", command.trade_no)
    await PaymentService(repo, provider).tick()
    if scenario == "unknown":
        repo.fail.assert_awaited_once_with(work, "PAYMENT_UNAVAILABLE")
        repo.apply.assert_not_awaited()
    else:
        result = repo.apply.await_args.args[1]
        assert result.state == {"cancel_paid": "paid", "cancel_before_create": "missing"}.get(
            scenario, "open"
        )
    if scenario in {"create", "missing_retry", "recover_open"}:
        repo.mark_submitted.assert_awaited_once_with(work)
        provider.create.assert_awaited_once_with(command)
    else:
        provider.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_payment_operation_has_total_deadline_before_lease_expiry() -> None:
    import asyncio

    from ecommerce_agent.commerce.payment_service import PaymentService

    command = PaymentCommand(uuid4(), 100, "CNY", "商品", datetime.now(UTC) + timedelta(minutes=15))
    work = PaymentWork(command, uuid4(), uuid4(), uuid4(), False, True)
    repo, provider = AsyncMock(), AsyncMock()
    repo.claim.return_value = work
    provider.key = "wechatpay:test"

    async def forever(_: PaymentCommand) -> ProviderSnapshot:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    provider.query.side_effect = forever
    await PaymentService(repo, provider, deadline_seconds=0.01).tick()
    repo.fail.assert_awaited_once_with(work, "PAYMENT_UNAVAILABLE")
    repo.apply.assert_not_awaited()
