import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.models.usage import ModelUsage, RunUsage
from ecommerce_agent.infrastructure.models.openai_responses_protocol import parse_openai_usage


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {"input_tokens": True, "output_tokens": 2},
        {"input_tokens": -1, "output_tokens": 2},
        {"input_tokens": "3", "output_tokens": 2},
        {"input_tokens": 3, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 4}},
    ],
)
def test_invalid_or_absent_usage_is_unknown(value: object) -> None:
    assert parse_openai_usage(value) is None


def test_strict_valid_usage_and_partial_aggregation() -> None:
    usage = parse_openai_usage(
        {"input_tokens": 8, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 3}}
    )
    assert usage == ModelUsage(input_tokens=8, output_tokens=2, cached_input_tokens=3)
    aggregate = RunUsage().attempt().report(usage).attempt()
    assert aggregate.input_tokens == 8
    assert aggregate.model_calls == 2 and aggregate.reported_calls == 1
    assert aggregate.complete is False
    assert RunUsage().attempt().input_tokens is None


def test_counter_rejects_coercion() -> None:
    with pytest.raises(ValidationError):
        ModelUsage(input_tokens=True, output_tokens=0)


@pytest.mark.parametrize(
    "fields",
    [
        {"model_calls": 1, "reported_calls": 2},
        {"model_calls": 0, "reported_calls": 0, "complete": True},
        {
            "model_calls": 2,
            "reported_calls": 1,
            "complete": True,
            "input_tokens": 3,
            "output_tokens": 4,
        },
        {
            "model_calls": 1,
            "reported_calls": 1,
            "complete": True,
            "input_tokens": 3,
            "output_tokens": 4,
            "cached_input_tokens": 5,
        },
        {"input_tokens": 0},
        {"model_calls": 1, "reported_calls": 1, "input_tokens": 3},
        {"complete": "false"},
    ],
)
def test_aggregate_rejects_inconsistent_metadata(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RunUsage.model_validate(fields)


@pytest.mark.parametrize("total", [True, "10", 9, -1])
def test_inconsistent_provider_total_is_unknown(total: object) -> None:
    assert (
        parse_openai_usage({"input_tokens": 8, "output_tokens": 2, "total_tokens": total}) is None
    )
