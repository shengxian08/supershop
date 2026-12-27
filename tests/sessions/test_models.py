from uuid import uuid4

import pytest

from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    FailureCategory,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
)


def test_begin_command_keeps_identity_out_of_the_client_contract() -> None:
    owner = SessionOwner(tenant_id=uuid4(), customer_id=uuid4(), subject="oidc-subject")
    command = BeginRunCommand(
        owner=owner,
        proposed_run_id=uuid4(),
        trace_id=uuid4(),
        client_request_id=uuid4(),
        session_id=None,
        request_fingerprint="a" * 64,
    )

    assert command.owner is owner
    assert command.session_id is None


@pytest.mark.parametrize("fingerprint", ("not-a-digest", "A" * 64, "a" * 63))
def test_begin_command_rejects_noncanonical_request_fingerprint(fingerprint: str) -> None:
    with pytest.raises(ValueError, match="Invalid session command"):
        BeginRunCommand(
            owner=SessionOwner(uuid4(), uuid4(), "subject"),
            proposed_run_id=uuid4(),
            trace_id=uuid4(),
            client_request_id=uuid4(),
            session_id=None,
            request_fingerprint=fingerprint,
        )


def test_finish_command_allows_visible_text_only_for_success() -> None:
    command = FinishRunCommand(
        run_id=uuid4(),
        status=RunStatus.SUCCEEDED,
        model_step_count=1,
        tool_call_count=0,
        user_text="请查询订单",
        assistant_text="订单正在运输中。",
    )

    assert command.failure_category is None

    with pytest.raises(ValueError, match="Invalid session command"):
        FinishRunCommand(
            run_id=uuid4(),
            status=RunStatus.FAILED,
            model_step_count=0,
            tool_call_count=0,
            failure_category=FailureCategory.INTERNAL_ERROR,
            user_text="do not persist failures",
        )


def test_store_errors_are_fixed_and_payload_free() -> None:
    error = SessionStoreError(SessionStoreErrorCode.REQUEST_CONFLICT)

    assert str(error) == "The request conflicts with an existing request."
    assert error.__cause__ is None
    assert error.__context__ is None
