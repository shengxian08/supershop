from uuid import UUID

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.fulfillment import DispatchInput


@pytest.mark.parametrize(
    "carrier,tracking",
    [(" ", "SF123"), ("顺丰\n", "SF123"), ("顺丰", "SF 123"), ("顺丰", "https://evil.test")],
)
def test_dispatch_rejects_unsafe_shipping_text(carrier: str, tracking: str) -> None:
    with pytest.raises(ValidationError):
        DispatchInput(
            client_request_id=UUID("00000000-0000-4000-8000-000000000001"),
            carrier=carrier,
            tracking_number=tracking,
        )
