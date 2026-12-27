import asyncio
from datetime import UTC, datetime
from typing import Literal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.payment_reviews import (
    PaymentReviewService,
    PaymentReviewWork,
    SubmitPaymentRecheck,
)
from ecommerce_agent.commerce.payments import (
    PaymentCommand,
    PaymentError,
    PaymentWork,
    ProviderSnapshot,
)
from ecommerce_agent.commerce.purchasing import PurchaseScope


def test_recheck_reason_does_not_accept_identity_or_control_characters() -> None:
    for body in [
        {"client_request_id": str(uuid4()), "reason": "check", "state": "paid"},
        {"client_request_id": str(uuid4()), "reason": "bad\x00reason"},
        {"client_request_id": str(uuid4()), "reason": "bad\n"},
        {"client_request_id": str(uuid4()), "reason": " "},
    ]:
        with pytest.raises(ValidationError):
            SubmitPaymentRecheck.model_validate(body)


@pytest.mark.asyncio
async def test_disabled_review_worker_does_not_claim_or_call_provider() -> None:
    repository = Mock()
    repository.claim = AsyncMock()
    assert await PaymentReviewService(repository, None).tick() is False
    repository.claim.assert_not_awaited()


def work() -> PaymentReviewWork:
    actor = PurchaseScope(uuid4(), uuid4(), "manager")
    payment = PaymentWork(
        PaymentCommand(uuid4(), 100, "CNY", "name", datetime.now(UTC)),
        actor.tenant_id,
        uuid4(),
        uuid4(),
        True,
        False,
    )
    return PaymentReviewWork(payment, uuid4(), actor)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["paid", "closed", "missing", "open", "processing", "review"])
async def test_recheck_only_queries_even_if_cancelled_or_never_submitted(
    state: Literal["paid", "closed", "missing", "open", "processing", "review"],
) -> None:
    value = work()
    snapshot = ProviderSnapshot(state, value.payment.command.trade_no)
    repository = Mock()
    repository.claim, repository.complete, repository.fail = (
        AsyncMock(return_value=value),
        AsyncMock(),
        AsyncMock(),
    )
    provider = Mock(key="test-provider")
    provider.query, provider.create, provider.close = (
        AsyncMock(return_value=snapshot),
        AsyncMock(),
        AsyncMock(),
    )
    assert await PaymentReviewService(repository, provider).tick()
    provider.query.assert_awaited_once_with(value.payment.command)
    provider.create.assert_not_awaited()
    provider.close.assert_not_awaited()
    repository.complete.assert_awaited_once_with(value, snapshot)
    repository.fail.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [False, True])
async def test_recheck_provider_failure_has_finite_persistent_outcome(timeout: bool) -> None:
    value = work()
    repository = Mock()
    repository.claim, repository.complete, repository.fail = (
        AsyncMock(return_value=value),
        AsyncMock(),
        AsyncMock(),
    )
    provider = Mock(key="test-provider")

    async def query(command: PaymentCommand) -> ProviderSnapshot:
        del command
        if timeout:
            await asyncio.sleep(1)
        raise PaymentError("PAYMENT_VERIFICATION_FAILED")

    provider.query = AsyncMock(side_effect=query)
    assert await PaymentReviewService(repository, provider, deadline_seconds=0.01).tick()
    repository.complete.assert_not_awaited()
    repository.fail.assert_awaited_once_with(
        value, "PAYMENT_UNAVAILABLE" if timeout else "PAYMENT_VERIFICATION_FAILED"
    )
