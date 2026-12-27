from collections.abc import Callable
from fractions import Fraction
from typing import cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.runtime.contracts import (
    AgentRunError,
    AgentRunFailure,
    AgentRunSuccess,
    AgentRuntimeOptions,
)

RUN_ID = UUID("00000000-0000-0000-0000-000000000901")


def test_runtime_options_accept_explicit_valid_limits() -> None:
    options = AgentRuntimeOptions(
        max_steps=6,
        max_tool_calls=4,
        run_timeout_seconds=20.0,
        model_timeout_seconds=8.0,
        max_answer_bytes=32_768,
    )
    assert options.max_steps == 6
    assert options.max_tool_calls == 4


def test_runtime_options_normalize_real_timeouts_to_builtin_float() -> None:
    options = AgentRuntimeOptions(
        max_steps=6,
        max_tool_calls=4,
        run_timeout_seconds=cast(float, Fraction(3, 2)),
        model_timeout_seconds=cast(float, Fraction(1, 4)),
        max_answer_bytes=32_768,
    )

    assert type(options.run_timeout_seconds) is float
    assert type(options.model_timeout_seconds) is float
    assert options.run_timeout_seconds == 1.5
    assert options.model_timeout_seconds == 0.25


@pytest.mark.parametrize(
    "value",
    (
        pytest.param(Fraction(1, 10**400), id="underflow-to-zero"),
        pytest.param(Fraction(10**400, 1), id="overflow"),
    ),
)
@pytest.mark.parametrize("field", ("run", "model"))
def test_runtime_options_reject_real_timeouts_that_cannot_be_safe_floats(
    value: Fraction,
    field: str,
) -> None:
    run_timeout = value if field == "run" else Fraction(1, 1)
    model_timeout = value if field == "model" else Fraction(1, 1)

    with pytest.raises(ValueError, match="must be positive and finite"):
        AgentRuntimeOptions(
            max_steps=6,
            max_tool_calls=4,
            run_timeout_seconds=cast(float, run_timeout),
            model_timeout_seconds=cast(float, model_timeout),
            max_answer_bytes=32_768,
        )


@pytest.mark.parametrize(
    "factory",
    (
        lambda: AgentRuntimeOptions(0, 4, 20.0, 8.0, 32_768),
        lambda: AgentRuntimeOptions(True, 4, 20.0, 8.0, 32_768),
        lambda: AgentRuntimeOptions(6, -1, 20.0, 8.0, 32_768),
        lambda: AgentRuntimeOptions(6, True, 20.0, 8.0, 32_768),
        lambda: AgentRuntimeOptions(6, 4, 0.0, 8.0, 32_768),
        lambda: AgentRuntimeOptions(6, 4, float("nan"), 8.0, 32_768),
        lambda: AgentRuntimeOptions(6, 4, 20.0, float("inf"), 32_768),
        lambda: AgentRuntimeOptions(6, 4, 20.0, 8.0, 0),
        lambda: AgentRuntimeOptions(6, 4, 20.0, 8.0, True),
    ),
)
def test_runtime_options_reject_invalid_values(
    factory: Callable[[], AgentRuntimeOptions],
) -> None:
    with pytest.raises(ValueError):
        factory()


def test_public_results_are_immutable_and_safe() -> None:
    success = AgentRunSuccess(
        run_id=RUN_ID,
        answer="Order 10086 is processing.",
        model_steps=2,
        tool_calls=1,
    )
    failure = AgentRunFailure(
        run_id=RUN_ID,
        error=AgentRunError(
            code="MODEL_TIMEOUT",
            message="Model invocation timed out.",
            retryable=True,
        ),
        model_steps=1,
        tool_calls=0,
    )
    assert success.status == "success"
    assert failure.status == "error"
    with pytest.raises(ValidationError):
        success.answer = "changed"


def test_runtime_public_contracts_reject_extra_and_blank_message() -> None:
    with pytest.raises(ValidationError):
        AgentRunSuccess.model_validate(
            {
                "run_id": RUN_ID,
                "answer": "done",
                "model_steps": 1,
                "tool_calls": 0,
                "unexpected": True,
            }
        )
    with pytest.raises(ValidationError):
        AgentRunError(
            code="MODEL_TIMEOUT",
            message="   ",
            retryable=True,
        )


@pytest.mark.parametrize("value", (True, "1", 1.0))
def test_public_result_counts_reject_integer_coercion(value: object) -> None:
    with pytest.raises(ValidationError):
        AgentRunSuccess.model_validate(
            {
                "run_id": str(RUN_ID),
                "answer": "done",
                "model_steps": value,
                "tool_calls": 0,
            }
        )
    with pytest.raises(ValidationError):
        AgentRunFailure.model_validate(
            {
                "run_id": str(RUN_ID),
                "error": {"code": "MODEL_TIMEOUT", "message": "timed out"},
                "model_steps": 0,
                "tool_calls": value,
            }
        )


@pytest.mark.parametrize("value", (1, "true"))
def test_error_retryable_rejects_bool_coercion(value: object) -> None:
    with pytest.raises(ValidationError):
        AgentRunError.model_validate(
            {"code": "MODEL_TIMEOUT", "message": "timed out", "retryable": value}
        )


def test_nested_public_contracts_are_frozen_and_reject_extra_fields() -> None:
    error = AgentRunError(code="MODEL_TIMEOUT", message="timed out")
    failure = AgentRunFailure(
        run_id=RUN_ID,
        error=error,
        model_steps=0,
        tool_calls=0,
    )
    with pytest.raises(ValidationError):
        error.retryable = True
    with pytest.raises(ValidationError):
        AgentRunError.model_validate(
            {"code": "MODEL_TIMEOUT", "message": "timed out", "unexpected": True}
        )
    with pytest.raises(ValidationError):
        AgentRunFailure.model_validate(
            {
                "run_id": RUN_ID,
                "error": error,
                "model_steps": 0,
                "tool_calls": 0,
                "unexpected": True,
            }
        )
    assert failure.error is error


def test_error_code_rejects_values_outside_closed_set() -> None:
    with pytest.raises(ValidationError):
        AgentRunError.model_validate({"code": "INTERNAL_EXCEPTION", "message": "failed"})
