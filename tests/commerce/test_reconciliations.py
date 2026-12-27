from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce import reconciliations


def test_date_window_clamps_calendar_month_and_uses_shanghai_cutoff() -> None:
    before = reconciliations.bill_window(datetime(2026, 5, 31, 1, 59, tzinfo=UTC))
    after = reconciliations.bill_window(datetime(2026, 5, 31, 2, tzinfo=UTC))
    assert before == (date(2026, 2, 28), date(2026, 5, 29))
    assert after == (date(2026, 2, 28), date(2026, 5, 30))


def test_submit_reason_rejects_controls_before_normalization() -> None:
    with pytest.raises(ValidationError):
        reconciliations.SubmitReconciliation(
            client_request_id=uuid4(), bill_date=date(2026, 9, 11), reason="daily\ncheck"
        )
    body = reconciliations.SubmitReconciliation(
        client_request_id=uuid4(), bill_date=date(2026, 9, 11), reason=" daily   check "
    )
    assert body.reason == "daily check"
