from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.aftersales import AfterSaleAction, AfterSaleInput


@pytest.mark.parametrize("value", [" ", "a\nb", "a\u200bb", "x" * 501])
def test_reason_rejects_private_control_text(value: str) -> None:
    with pytest.raises(ValidationError):
        AfterSaleInput(client_request_id=uuid4(), reason=value)


@pytest.mark.parametrize(
    "action,fields",
    [
        ("approve", {}),
        ("accept_return", {"note": "ok"}),
        ("withdraw", {"note": "x"}),
        ("resume_refund", {}),
        ("ship_return", {"carrier": "ok"}),
    ],
)
def test_action_requires_exact_fields(action: str, fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        AfterSaleAction.model_validate(
            dict(client_request_id=uuid4(), expected_version=1, action=action, **fields)
        )
