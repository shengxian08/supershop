from uuid import uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput


def test_dispatch_proposal_never_accepts_identity_state_or_execution_key() -> None:
    for key, value in {
        "tenant_id": str(uuid4()),
        "status": "shipped",
        "client_request_id": str(uuid4()),
    }.items():
        with pytest.raises(ValidationError):
            DispatchProposalInput.model_validate(
                {
                    "order_id": str(uuid4()),
                    "carrier": "顺丰",
                    "tracking_number": "SF123",
                    key: value,
                }
            )
