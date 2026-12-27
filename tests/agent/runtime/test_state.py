from typing import cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelContinuation,
    ModelToolCall,
)
from ecommerce_agent.agent.runtime.errors import (
    DuplicateToolCallError,
    DuplicateToolCallIdError,
    DuplicateToolObservationError,
    PendingToolCallError,
    TerminalStateError,
    ToolObservationNameMismatchError,
    UnknownToolCallObservationError,
)
from ecommerce_agent.agent.runtime.runtime import _tool_call_fingerprint
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.tools.contracts import JsonObject, ToolCallRequest, ToolSuccess

RUN_ID = UUID("00000000-0000-0000-0000-000000000901")


def call(call_id: str = "call_001", order_no: str = "10086") -> ModelToolCall:
    return ModelToolCall(
        request=ToolCallRequest(
            tool_call_id=call_id,
            name="get_order_status",
            arguments={"order_no": order_no},
        )
    )


def success(call_id: str = "call_001", tool_name: str = "get_order_status") -> ToolSuccess:
    return ToolSuccess(
        tool_call_id=call_id,
        tool_name=tool_name,
        output={"status": "processing"},
    )


def test_initial_state_is_open_empty_and_zero_counted() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    assert state.run_id == RUN_ID
    assert state.user_message == "message"
    assert state.model_steps == 0
    assert state.tool_calls == 0
    assert state.transcript == ()
    assert state.final_answer is None
    assert state.is_terminal is False


def test_state_records_a_complete_call_observation_pair_and_answer() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="Where is order 10086?")
    decision = call()
    state.start_model_step()
    state.ensure_tool_call_is_new(decision, "fingerprint-1")
    state.record_tool_call(decision, "fingerprint-1")
    state.record_tool_result(success())
    state.start_model_step()
    state.record_answer(ModelAnswer(content="The order is processing."))
    assert state.model_steps == 2
    assert state.tool_calls == 1
    assert state.transcript == (decision, success())
    assert state.final_answer == ModelAnswer(content="The order is processing.")
    assert state.is_terminal is True


def test_state_rejects_duplicate_id_before_mutation() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    state.record_tool_call(call(), "fingerprint-1")
    with pytest.raises(DuplicateToolCallIdError):
        state.ensure_tool_call_is_new(call(), "fingerprint-2")
    assert state.tool_calls == 1


def test_state_rejects_duplicate_fingerprint_with_a_new_id() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    state.record_tool_call(call(), "same")
    with pytest.raises(DuplicateToolCallError):
        state.ensure_tool_call_is_new(call("call_002"), "same")


def test_observation_requires_matching_pending_call_and_name() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    with pytest.raises(UnknownToolCallObservationError):
        state.record_tool_result(success())
    state.record_tool_call(call(), "fingerprint")
    with pytest.raises(ToolObservationNameMismatchError):
        state.record_tool_result(success(tool_name="other_tool"))
    state.record_tool_result(success())
    with pytest.raises(DuplicateToolObservationError):
        state.record_tool_result(success())


def test_terminal_state_rejects_further_mutation_and_transcript_is_immutable() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    state.start_model_step()
    state.record_answer(ModelAnswer(content="done"))
    with pytest.raises(TerminalStateError):
        state.start_model_step()
    with pytest.raises(AttributeError):
        cast(list[object], state.transcript).append(call())


def test_record_tool_call_rechecks_duplicate_and_preserves_state() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    first = call()
    state.record_tool_call(first, "same")
    before = (state.tool_calls, state.transcript)
    with pytest.raises(DuplicateToolCallError):
        state.record_tool_call(call("call_002"), "same")
    assert (state.tool_calls, state.transcript) == before


def test_answer_is_rejected_while_tool_call_is_pending() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    state.record_tool_call(call(), "fingerprint")
    with pytest.raises(PendingToolCallError):
        state.record_answer(ModelAnswer(content="premature"))
    assert state.final_answer is None
    assert state.is_terminal is False


def test_whitespace_only_user_message_is_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentRunState(run_id=RUN_ID, user_message=" \n\t ")


def test_mismatched_observation_keeps_original_call_pending() -> None:
    state = AgentRunState(run_id=RUN_ID, user_message="message")
    state.record_tool_call(call(), "fingerprint")
    with pytest.raises(ToolObservationNameMismatchError):
        state.record_tool_result(success(tool_name="other_tool"))
    state.record_tool_result(success())
    assert state.transcript == (call(), success())


def test_state_retains_opaque_continuation_without_interpreting_it() -> None:
    continuation = ModelContinuation(
        format="any.provider.format.v9",
        items=cast(
            tuple[JsonObject, ...],
            ({"provider_field": {"opaque": ["value"]}},),
        ),
    )
    decision = ModelToolCall(
        request=call().request,
        continuation=continuation,
    )
    state = AgentRunState(run_id=RUN_ID, user_message="message")

    state.record_tool_call(decision, "fingerprint")

    assert state.transcript == (decision,)
    assert state.transcript[0].continuation == continuation


def test_tool_call_fingerprint_ignores_continuation() -> None:
    request = call().request
    first = ModelToolCall(
        request=request,
        continuation=ModelContinuation(
            format="provider.output.v1",
            items=({"sequence": 1},),
        ),
    )
    second = ModelToolCall(
        request=request,
        continuation=ModelContinuation(
            format="another.provider.v2",
            items=cast(
                tuple[JsonObject, ...],
                ({"different": ["opaque", "state"]},),
            ),
        ),
    )

    assert _tool_call_fingerprint(first) == _tool_call_fingerprint(second)
