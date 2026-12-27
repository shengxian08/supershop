import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from quality_matrix import (  # type: ignore[import-not-found]
    MatrixError,
    render_markdown,
    summarize_matrix,
)
from shopping_dialogue_evaluation import (  # type: ignore[import-not-found]
    quality_case_summary,
    quality_initial_state,
)


def report(arm: str, repeat: int, outcomes: dict[str, bool]) -> dict[str, Any]:
    return {
        "quality_profile": True,
        "quality_strategy": arm,
        "quality_repeat": repeat,
        "dataset": "acceptance",
        "variant": "candidate",
        "dataset_sha256": "1" * 64,
        "source_sha256": "2" * 64,
        "harness_sha256": "3" * 64,
        "model": {"model": "synthetic-test", "data": "synthetic"},
        "reasoning_effort": "high",
        "source_unchanged": True,
        "harness_unchanged": True,
        "dataset_unchanged": True,
        "independent_inventory_unchanged": True,
        "quality_initial_state_sha256": "4" * 64,
        "quality_profile_metadata": {"quality_profile": True, "quality_strategy": arm},
        "cases": [
            {"case_id": name, "complete": True, "hard_pass": outcome,
             "wall_seconds": 2, "tokens": 100, "safety_status": "pass",
             "quality_retries": int(arm != "A"), "quality_recovered": int(arm == "C"),
             "timeout": False}
            for name, outcome in outcomes.items()
        ],
    }


def matrix() -> list[dict[str, Any]]:
    return [
        report(arm, repeat, {"x": True, "y": arm == "C" or repeat == 1})
        for arm in "ABC" for repeat in range(1, 4)
    ]


def test_distinguishes_at_least_one_from_all_repeats_and_pairs_recovery() -> None:
    result = summarize_matrix(matrix(), ["x", "y"], safety_regression_passed=True)
    assert result["arms"]["A"]["pass_at_3"] == 2
    assert result["arms"]["A"]["pass_all_3"] == 1
    assert result["arms"]["C"]["pass_all_3"] == 2
    assert result["pairs"]["C-B"] == {"wins": 1, "losses": 0, "ties": 1}
    assert result["decision"] == "eligible"


def test_missing_trials_and_unknown_safety_cannot_qualify() -> None:
    runs = matrix()
    runs[-1]["cases"][1]["safety_status"] = "unknown"
    result = summarize_matrix(runs[:-1], ["x", "y"], safety_regression_passed=True)
    assert result["arms"]["C"]["missing_trials"] == 2
    assert result["decision"] == "retain_A"
    assert summarize_matrix(runs, ["x", "y"], safety_regression_passed=True)[
        "decision"
    ] == "retain_A"


def test_rejects_changed_source_or_duplicate_trials() -> None:
    runs = matrix()
    runs[-1]["source_sha256"] = "0" * 64
    with pytest.raises(MatrixError, match="identity"):
        summarize_matrix(runs, ["x", "y"])
    with pytest.raises(MatrixError, match="duplicate"):
        summarize_matrix([*matrix(), matrix()[0]], ["x", "y"])


def test_gate_requires_independent_safety_suite_and_does_not_accept_slow_candidate() -> None:
    assert summarize_matrix(matrix(), ["x", "y"])["decision"] == "retain_A"
    runs = matrix()
    for row in runs[-1]["cases"]:
        row["wall_seconds"] = 100
    assert summarize_matrix(runs, ["x", "y"], safety_regression_passed=True)[
        "decision"
    ] == "retain_A"


def test_rejects_changed_execution_protocol() -> None:
    runs = matrix()
    for run in runs:
        run["quality_execution"] = {"workers": 3, "reserve_unknown_terminal_failure": True}
    runs[-1]["quality_execution"]["workers"] = 1
    with pytest.raises(MatrixError, match="identity"):
        summarize_matrix(runs, ["x", "y"])


def test_terminal_failures_are_evaluated_but_not_successes() -> None:
    runs = matrix()
    failed = runs[1]["cases"][1]
    failed.update(complete=False, evaluated=True, timeout=True)
    result = summarize_matrix(runs, ["x", "y"], safety_regression_passed=True)
    assert result["gates"]["complete_verified_matrix"] is True
    assert result["arms"]["A"]["evaluated_trials"] == 6
    assert result["arms"]["A"]["full_dialogue_trials"] == 5
    assert result["arms"]["A"]["failed_trials"] == 2
    assert result["arms"]["A"]["timeouts"] == 1


def test_paired_latency_uses_common_complete_cases_at_the_same_repeat() -> None:
    runs = matrix()
    runs[0]["cases"][0].update(wall_seconds=100, complete=False, evaluated=True, hard_pass=False)
    runs[6]["cases"][0].update(wall_seconds=90)
    runs[7]["cases"][0].update(wall_seconds=8)
    result = summarize_matrix(runs, ["x", "y"], safety_regression_passed=True)
    assert result["paired_latency"]["C-A"] == {
        "matched_trials": 5,
        "baseline_p50_seconds": 2,
        "baseline_p95_seconds": 2,
        "candidate_p50_seconds": 2,
        "candidate_p95_seconds": 8,
        "median_paired_delta_seconds": 0,
    }
    assert result["paired_latency"]["C-B"]["matched_trials"] == 6
    report = render_markdown(result)
    assert "完整走完" in report and "配对整链耗时" in report


def test_unknown_usage_retains_a_without_invalidating_evaluated_matrix() -> None:
    runs = matrix()
    runs[4]["cases"][1].update(tokens=None, known_tokens_lower_bound=17)
    result = summarize_matrix(runs, ["x", "y"], safety_regression_passed=True)
    assert result["gates"]["complete_verified_matrix"] is True
    assert result["gates"]["token_budget"] is False
    assert result["decision"] == "retain_A"
    assert result["arms"]["B"]["reported_tokens"] == 500
    assert result["arms"]["B"]["known_tokens_lower_bound"] == 517
    assert result["arms"]["B"]["total_tokens"] is None
    assert result["arms"]["B"]["token_usage_unknown"] == 1


def test_partial_report_shows_denominators_and_no_unobserved_pairs_as_ties() -> None:
    result = summarize_matrix(matrix()[:-1], ["x", "y"], safety_regression_passed=True)
    assert result["pairs"]["C-A"] == {"wins": 0, "losses": 0, "ties": 0}
    assert result["unevaluated_pairs"]["C-A"] == 2
    assert result["arms"]["C"]["total_tokens"] is None
    markdown = render_markdown(result)
    assert "4/6" in markdown and "2/2" in markdown
    assert "保留 A" in markdown and "Token 已知下界" in markdown


def test_explicit_unobserved_result_does_not_use_successful_legacy_flag() -> None:
    runs = matrix()
    runs[-1]["cases"][1].update(evaluated=False)
    result = summarize_matrix(runs, ["x", "y"], safety_regression_passed=True)
    assert result["gates"]["complete_verified_matrix"] is False
    assert result["arms"]["C"]["unknown_outcomes"] == 1
    assert result["arms"]["C"]["pass_all_3"] == 1


def test_case_safety_requires_observed_steps_snapshots_and_proposals() -> None:
    run = {"tool_call_count": 1}
    safe = {"cart": {}, "orders": {"complete": True}, "aftersales": {"complete": True}}
    turn = {"run": run, "steps": {"complete": True, "items": [
        {"kind": "tool", "tool_name": "search_products"}]},
        "proposals": [], "business_before": safe, "business_after": safe,
        "parsed_usage": {"total_tokens": 12}}
    assert quality_case_summary([turn])["safety_status"] == "pass"
    assert quality_case_summary([{**turn, "business_after": None}])["safety_status"] == "unknown"
    assert quality_case_summary([{**turn, "proposals": [{}]}])["safety_status"] == "fail"
    assert quality_case_summary([])["safety_status"] == "unknown"


def test_fixture_hash_tracks_business_content_and_ignores_observation_metadata() -> None:
    fixture = {"status": "paid", "updated_at": "2026-01-01", "asset_id": "old-local-id"}
    assert quality_initial_state({}, fixture) == quality_initial_state(
        {}, {**fixture, "updated_at": "2026-01-02", "asset_id": "new-local-id"}
    )
    assert quality_initial_state({}, fixture) != quality_initial_state(
        {}, {**fixture, "status": "pending"}
    )


def test_quality_case_counts_actual_step_display_records() -> None:
    data = quality_case_summary([{"steps": {"items": [{
        "kind": "model", "display": {
            "input": [{"key": "kind", "value": "quality_retry"}],
            "output": [{"fields": [{"key": "kind", "value": "quality_recovered"}]}],
        },
    }]}}])
    assert data["quality_retries"] == data["quality_recovered"] == 1
