from uuid import uuid4

import pytest
from pydantic import ValidationError


def test_payment_request_cannot_supply_amount_identity_or_redirect() -> None:
    from ecommerce_agent.commerce.payments import StartPayment

    assert StartPayment.model_validate({"client_request_id": str(uuid4())})
    for field in ("amount", "tenant_id", "subject", "return_url", "status"):
        with pytest.raises(ValidationError):
            StartPayment.model_validate({"client_request_id": str(uuid4()), field: "injected"})
