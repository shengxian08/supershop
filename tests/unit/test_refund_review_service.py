from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.aftersales import RefundError
from ecommerce_agent.commerce.refund_reviews import RefundReviewService, SubmitRefundRecheck


def test_reason_normalized_and_controls_rejected() -> None:
    assert (
        SubmitRefundRecheck(client_request_id=uuid4(), reason="  核查  退款 ").reason == "核查 退款"
    )
    for reason in [" ", "a\nb", "a\tb", "a\x00b", "a\u200bb"]:
        with pytest.raises(ValidationError):
            SubmitRefundRecheck(client_request_id=uuid4(), reason=reason)


@pytest.mark.asyncio
async def test_worker_only_queries_missing_original() -> None:
    work = SimpleNamespace(refund=SimpleNamespace(command=object()))
    repository = SimpleNamespace(
        claim=AsyncMock(return_value=work), complete=AsyncMock(), fail=AsyncMock()
    )
    provider = SimpleNamespace(
        key="test",
        query=AsyncMock(return_value=SimpleNamespace(state="missing")),
        submit=AsyncMock(),
    )
    assert await RefundReviewService(repository, provider).tick()
    provider.query.assert_awaited_once_with(work.refund.command)
    provider.submit.assert_not_called()
    repository.complete.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "verification"])
async def test_query_failures_have_terminal_safe_codes(failure: str) -> None:
    work = SimpleNamespace(refund=SimpleNamespace(command=object()))
    repository = SimpleNamespace(
        claim=AsyncMock(return_value=work), complete=AsyncMock(), fail=AsyncMock()
    )
    provider = SimpleNamespace(key="test", query=AsyncMock(), submit=AsyncMock())
    provider.query.side_effect = (
        TimeoutError() if failure == "timeout" else RefundError("REFUND_VERIFICATION_FAILED")
    )
    assert await RefundReviewService(repository, provider).tick()
    repository.fail.assert_awaited_once_with(
        work, "REFUND_UNAVAILABLE" if failure == "timeout" else "REFUND_VERIFICATION_FAILED"
    )
    repository.complete.assert_not_called()
    provider.submit.assert_not_called()


@pytest.mark.asyncio
async def test_unconfigured_worker_does_not_claim() -> None:
    repository = SimpleNamespace(claim=AsyncMock())
    service = RefundReviewService(repository, None)
    assert service.provider_key is None and not await service.tick()
    repository.claim.assert_not_called()


@pytest.mark.parametrize("deadline", [0, -1, 31, float("inf")])
def test_deadline_must_fit_lease(deadline: float) -> None:
    with pytest.raises(ValueError):
        RefundReviewService(SimpleNamespace(), None, deadline_seconds=deadline)
