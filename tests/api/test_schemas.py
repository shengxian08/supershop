from uuid import UUID

import pytest
from pydantic import ValidationError

from ecommerce_agent.api.schemas.agent_chat import (
    AgentChatErrorResponse,
    AgentChatFailureResponse,
    AgentChatRequest,
    AgentChatSuccessResponse,
    InternalErrorDetail,
    InternalErrorResponse,
    RequestValidationErrorDetail,
    RequestValidationErrorResponse,
    ValidationIssueResponse,
)

RUN_ID = UUID("00000000-0000-0000-0000-000000000901")


def test_request_trims_message_and_forbids_all_other_fields() -> None:
    assert AgentChatRequest(message="  Where is order 10086?  ").message == (
        "Where is order 10086?"
    )

    with pytest.raises(ValidationError):
        AgentChatRequest.model_validate(
            {"message": "message", "tenant_id": "attacker-selected"}
        )


@pytest.mark.parametrize("message", ("", "   ", "\n\t", "x" * 8_001))
def test_request_rejects_blank_or_oversized_message(message: str) -> None:
    with pytest.raises(ValidationError):
        AgentChatRequest(message=message)


def test_success_and_controlled_failure_have_distinct_explicit_shapes() -> None:
    success = AgentChatSuccessResponse(
        run_id=RUN_ID,
        answer="Order 10086 is in transit.",
        model_steps=2,
        tool_calls=1,
    )
    failure = AgentChatFailureResponse(
        run_id=RUN_ID,
        error=AgentChatErrorResponse(
            code="MODEL_TIMEOUT",
            message="Model invocation timed out.",
            retryable=True,
        ),
        model_steps=1,
        tool_calls=0,
    )

    assert success.model_dump(mode="json")["status"] == "success"
    assert failure.model_dump(mode="json")["status"] == "error"

    with pytest.raises(ValidationError):
        AgentChatSuccessResponse.model_validate(
            {**success.model_dump(mode="python"), "unexpected": True}
        )


def test_sanitized_transport_error_schemas_contain_no_submitted_input() -> None:
    validation = RequestValidationErrorResponse(
        error=RequestValidationErrorDetail(
            issues=(
                ValidationIssueResponse(
                    path=("body", "message"),
                    code="string_too_long",
                ),
            ),
        )
    )
    internal = InternalErrorResponse(error=InternalErrorDetail())

    assert validation.error.issues[0].message == "Invalid value."
    assert "input" not in validation.model_dump_json().lower()
    assert internal.error.code == "INTERNAL_ERROR"
