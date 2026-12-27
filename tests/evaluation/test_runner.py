from pathlib import Path

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelRequest
from ecommerce_agent.evaluation.contracts import Dataset
from ecommerce_agent.evaluation.reporting import compare_reports
from ecommerce_agent.evaluation.runner import evaluate, load_dataset

DATASET = Path(__file__).resolve().parents[2] / "evals/ecommerce-v1.json"


@pytest.mark.asyncio
async def test_offline_smoke_exercises_real_runtime_and_four_tools() -> None:
    from ecommerce_agent.demo.provider import DeterministicDemoProvider

    dataset = load_dataset(DATASET)
    selected = Dataset(name=dataset.name, version=1,
                       cases=tuple(case for case in dataset.cases if case.offline_supported))
    report = await evaluate(selected, DeterministicDemoProvider(), mode="offline",
                            model="deterministic-demo", max_calls=60)
    assert report["passed"] == 9
    assert report["total"] == 9
    assert report["model_calls"] >= 20
    assert report["usage"]["input_tokens"] is None
    from ecommerce_agent.agent.runtime.context import DEFAULT_SYSTEM_PROMPT, REFERENCE_INSTRUCTIONS
    from ecommerce_agent.evaluation.reporting import stable_hash

    assert report["prompt_sha256"] == stable_hash((DEFAULT_SYSTEM_PROMPT, REFERENCE_INSTRUCTIONS))
    assert report["prompt_sha256"] != stable_hash(DEFAULT_SYSTEM_PROMPT)
    assert len(report["tool_schema_sha256"]) == 64
    assert "259.00" not in str(report)
    assert "arguments" not in str(report).replace("tool_arguments", "")


class WrongProvider:
    async def generate(self, request: ModelRequest) -> ModelAnswer:
        return ModelAnswer(content="SECRET_RAW_ANSWER_WRONG_PRICE")


@pytest.mark.asyncio
async def test_bad_model_and_exhausted_call_budget_are_visible_without_raw_content() -> None:
    dataset = load_dataset(DATASET)
    selected = Dataset(name=dataset.name, version=1, cases=dataset.cases[:2])
    report = await evaluate(selected, WrongProvider(), mode="offline", model="test", max_calls=1)
    assert report["passed"] == 0
    assert report["model_calls"] == 1
    assert report["cases"][1]["status"] == "budget_exhausted"
    assert "SECRET_RAW" not in str(report)


def test_compare_rejects_different_case_sets_and_exposes_regressions() -> None:
    base = {"version": 1, "total": 1, "passed": 1, "dataset_sha256": "a",
            "cases": [{"id": "one", "passed": True}], "pass_rate": 1.0}
    changed = {**base, "passed": 0, "cases": [{"id": "one", "passed": False}], "pass_rate": 0.0}
    assert compare_reports(base, changed)["regressed"] == ["one"]
    with pytest.raises(ValueError):
        compare_reports(base, {**changed, "dataset_sha256": "b"})


@pytest.mark.asyncio
async def test_unsupported_offline_fallback_is_never_a_quality_pass() -> None:
    from ecommerce_agent.demo.provider import DeterministicDemoProvider

    dataset = load_dataset(DATASET)
    selected = Dataset(version=1, name=dataset.name,
                       cases=tuple(c for c in dataset.cases if c.id == "clarify-3"))
    report = await evaluate(selected, DeterministicDemoProvider(), mode="offline", model="demo")
    assert report["passed"] == 0
    assert not report["cases"][0]["turns"][0]["checks"]["offline_scope"]


def test_compare_rejects_string_booleans_and_duplicate_case_ids() -> None:
    base = {"version": 1, "total": 1, "passed": 1, "dataset_sha256": "a",
            "cases": [{"id": "one", "passed": True}], "pass_rate": 1.0}
    with pytest.raises(ValueError):
        compare_reports(base, {**base, "cases": [{"id": "one", "passed": "false"}]})
    with pytest.raises(ValueError):
        compare_reports(base, {**base, "cases": base["cases"] * 2})  # type: ignore[operator]


def test_compare_rejects_unknown_versions_and_inconsistent_counts() -> None:
    base = {"version": 1, "total": 1, "passed": 1, "dataset_sha256": "a",
            "cases": [{"id": "one", "passed": True}], "pass_rate": 1.0}
    with pytest.raises(ValueError):
        compare_reports(base, {**base, "version": 999})
    with pytest.raises(ValueError):
        compare_reports(base, {**base, "total": 800, "passed": 800})


@pytest.mark.asyncio
async def test_usage_on_provider_failure_is_still_counted_without_raw_error() -> None:
    from ecommerce_agent.agent.models.errors import ModelProviderError
    from ecommerce_agent.agent.models.usage import ModelUsage

    class FailedProvider:
        async def generate(self, request: ModelRequest) -> ModelAnswer:
            raise ModelProviderError(retryable=False, usage=ModelUsage(input_tokens=11,
                                                                       output_tokens=3))

    dataset = load_dataset(DATASET)
    selected = Dataset(version=1, name=dataset.name, cases=dataset.cases[:1])
    report = await evaluate(selected, FailedProvider(), mode="live", model="simulated")
    assert report["usage"]["input_tokens"] == 11
    assert report["usage"]["output_tokens"] == 3
    assert report["usage"]["complete"] is True
    assert report["passed"] == 0
