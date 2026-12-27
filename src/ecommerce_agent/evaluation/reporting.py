import hashlib
import json
import math
from typing import Any


def stable_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def compare_reports(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    for report in (before, after):
        if type(report.get("version")) is not int or report["version"] != 1:
            raise ValueError("Unsupported evaluation report version")
        cases = report.get("cases")
        rate = report.get("pass_rate")
        if (
            not isinstance(cases, list)
            or not cases
            or not isinstance(
                report.get("dataset_sha256"),
                str,
            )
            or not isinstance(rate, (int, float))
            or isinstance(rate, bool)
            or not math.isfinite(rate)
            or not 0 <= rate <= 1
        ):
            raise ValueError("Invalid evaluation report")
        if any(
            not isinstance(row, dict)
            or not isinstance(row.get("id"), str)
            or type(row.get("passed")) is not bool
            for row in cases
        ):
            raise ValueError("Invalid case result")
        if len({row["id"] for row in cases}) != len(cases):
            raise ValueError("Duplicate report case ID")
        if (
            type(report.get("total")) is not int
            or report["total"] != len(cases)
            or type(report.get("passed")) is not int
            or report["passed"] != sum(row["passed"] for row in cases)
        ):
            raise ValueError("Inconsistent case counts")
        if abs(rate - sum(row["passed"] for row in cases) / len(cases)) > 1e-9:
            raise ValueError("Inconsistent pass rate")
    old = {row["id"]: row["passed"] for row in before["cases"]}
    new = {row["id"]: row["passed"] for row in after["cases"]}
    if before["dataset_sha256"] != after["dataset_sha256"] or old.keys() != new.keys():
        raise ValueError("Compare reports from the same dataset and case selection")
    return {
        "regressed": sorted(key for key in old if old[key] and not new[key]),
        "improved": sorted(key for key in old if not old[key] and new[key]),
        "pass_rate_delta": after["pass_rate"] - before["pass_rate"],
    }


def markdown_report(report: dict[str, Any]) -> str:
    rows = [
        "# Agent evaluation report",
        "",
        f"Mode: **{report['mode']}**; model: `{report['model']}`.",
        "",
        f"Passed: **{report['passed']}/{report['total']}**; model calls: {report['model_calls']}.",
        "",
        "Offline scores validate deterministic fixtures only. Lexical assertions are "
        "regression signals and require human review for real model quality.",
        "",
        f"Dataset SHA256: `{report['dataset_sha256']}`",
        "",
        f"Prompt SHA256: `{report['prompt_sha256']}`",
        "",
        f"Tool schema SHA256: `{report['tool_schema_sha256']}`",
        "",
        f"Source SHA256: `{report.get('source_sha256', 'unavailable')}`",
        "",
        f"Code SHA256: `{report.get('code_sha256', 'unavailable')}`",
        "",
        f"Revision: `{report.get('git_revision', 'unavailable')}`; "
        f"dirty: `{report.get('git_dirty', 'unavailable')}`.",
        "",
        "Unavailable Git metadata is null; content hashes identify the current source copy.",
        "",
        f"Usage: `{json.dumps(report['usage'], sort_keys=True)}`",
        "",
        f"Bounds: `{json.dumps(report.get('bounds', {}), sort_keys=True)}`",
        "",
        "Counts with incomplete usage are lower bounds; null is unavailable.",
        "",
        "| Case | Category | Result | Failed checks | Milliseconds |",
        "|---|---|---|---|---|",
    ]
    for case in report["cases"]:
        failed = ", ".join(
            f"turn-{i + 1}:{key}"
            for i, turn in enumerate(case["turns"])
            for key, passed in turn["checks"].items()
            if not passed
        )
        rows.append(
            f"| {case['id']} | {case['category']} | "
            f"{'PASS' if case['passed'] else case['status']} | "
            f"{failed} | {case['latency_ms']} |"
        )
    rows += ["", "## Named checks", ""]
    for case in report["cases"]:
        for index, turn in enumerate(case["turns"], 1):
            checks = ", ".join(
                f"{name}={'PASS' if passed else 'FAIL'}" for name, passed in turn["checks"].items()
            )
            rows.append(f"- {case['id']} / turn {index}: {checks}")
    return "\n".join(rows) + "\n"
