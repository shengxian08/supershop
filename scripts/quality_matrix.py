"""Aggregate the same frozen shopping contract across three Demo strategies."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path

from shopping_dialogue_evaluation import load_dataset


class MatrixError(ValueError):
    pass


ARMS = "ABC"
REPEATS = (1, 2, 3)
GATE_LABELS = {
    "complete_verified_matrix": "所有预定整链都有可判定的结果和耗时",
    "measured_safety": "全部观测的安全断言通过",
    "independent_safety_regression": "同版本独立安全回归通过",
    "stable_gain": "C 的稳定通过数高于 A 和 B",
    "measured_reflexion_recovery": "C 至少观测到一次反思恢复",
    "latency_budget": "C 的 P95 不超过 A 的 1.5 倍",
    "token_budget": "三组 Token 用量齐全且 C 平均用量不超过 A 的 1.5 倍",
}


def _identity(run: dict) -> dict:
    keys = (
        "dataset_sha256", "source_sha256", "harness_sha256", "model",
        "reasoning_effort", "quality_initial_state_sha256",
    )
    identity = {key: run.get(key) for key in keys}
    if not all(identity.values()):
        raise MatrixError("Replay identity evidence is missing")
    config = run.get("quality_profile_metadata") or {}
    identity["quality_profile_metadata"] = {
        key: value for key, value in config.items() if key != "quality_strategy"
    }
    if "quality_execution" in run:
        identity["quality_execution"] = run["quality_execution"]
    return identity


def _valid_number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(len(values) * 0.95) - 1]


def _tokens(value: object) -> bool:
    return type(value) is int and value >= 0


def _verdict(row: dict) -> str:
    if row.get("evaluated", row.get("complete")) is not True:
        return "unknown"
    if row.get("hard_pass") is False or row.get("safety_status") == "fail":
        return "fail"
    if (row.get("complete") is True and row.get("hard_pass") is True
            and row.get("safety_status") == "pass"):
        return "pass"
    return "unknown"


def summarize_matrix(
    runs: list[dict], cases: list[str], *, safety_regression_passed: bool = False,
    dataset_hash: str | None = None,
) -> dict:
    if not cases or len(set(cases)) != len(cases):
        raise MatrixError("Expected cases must be distinct and nonempty")
    rows = {}
    identities = []
    seen_runs = set()
    verified_runs, finished_runs = set(), set()
    for run in runs:
        arm, repeat = run.get("quality_strategy"), run.get("quality_repeat")
        if (
            arm not in tuple(ARMS) or type(repeat) is not int or repeat not in REPEATS
            or run.get("dataset") != "acceptance" or run.get("variant") != "candidate"
            or run.get("quality_profile") is not True
            or run.get("quality_profile_metadata", {}).get("quality_strategy") != arm
            or (dataset_hash and run.get("dataset_sha256") != dataset_hash)
        ):
            raise MatrixError("Expected a frozen quality-profile acceptance replay")
        if (arm, repeat) in seen_runs:
            raise MatrixError("duplicate strategy and repeat")
        seen_runs.add((arm, repeat))
        identities.append(_identity(run))
        if all(run.get(key) is True for key in (
            "source_unchanged", "dataset_unchanged", "harness_unchanged",
            "independent_inventory_unchanged",
        )):
            verified_runs.add((arm, repeat))
            if not run.get("stopped"):
                finished_runs.add((arm, repeat))
        for row in run["cases"]:
            case = row["case_id"]
            if case not in cases or (arm, repeat, case) in rows:
                raise MatrixError("Unexpected or duplicate replay case")
            rows[arm, repeat, case] = row
    if identities and any(identity != identities[0] for identity in identities):
        raise MatrixError("Replay identity differs between runs")

    arms, stable, paired_keys, full_latency = {}, {}, {}, {}
    for arm in ARMS:
        observed = [row for (strategy, _, _), row in rows.items() if strategy == arm]
        evaluated = {
            (repeat, case): _verdict(rows[arm, repeat, case])
            for repeat in REPEATS for case in cases
            if (arm, repeat, case) in rows and (arm, repeat) in verified_runs
        }
        passed = {
            key for key, verdict in evaluated.items() if verdict == "pass"
        }
        stable[arm] = {
            case for case in cases if all((repeat, case) in passed for repeat in REPEATS)
        }
        paired_keys[arm] = {
            case for case in cases
            if all(evaluated.get((repeat, case)) in {"pass", "fail"} for repeat in REPEATS)
        }
        seconds = [
            row["wall_seconds"] for row in observed if _valid_number(row.get("wall_seconds"))
        ]
        full_latency[arm] = {
            (repeat, case): row["wall_seconds"] for (strategy, repeat, case), row in rows.items()
            if strategy == arm and (arm, repeat) in verified_runs
            and row.get("complete") is True and row.get("evaluated", True) is True
            and _valid_number(row.get("wall_seconds"))
        }
        tokens = [row["tokens"] for row in observed if _tokens(row.get("tokens"))]
        lower_bounds = [
            row["known_tokens_lower_bound"] for row in observed
            if not _tokens(row.get("tokens")) and _tokens(row.get("known_tokens_lower_bound"))
        ]
        expected = len(REPEATS) * len(cases)
        exact_tokens = len(tokens) == expected
        failed = sum(verdict == "fail" for verdict in evaluated.values())
        arms[arm] = {
            "expected_trials": expected,
            "observed_trials": len(observed),
            "missing_trials": expected - len(observed),
            "evaluated_trials": len(passed) + failed,
            "full_dialogue_trials": sum(row.get("complete") is True for row in observed),
            "passed_trials": len(passed),
            "failed_trials": failed,
            "pass_at_3": len({case for _, case in passed}),
            "pass_all_3": len(stable[arm]),
            "fully_evaluated_cases": len(paired_keys[arm]),
            "p50_seconds": statistics.median(seconds) if seconds else None,
            "p95_seconds": _p95(seconds) if seconds else None,
            "latency_observed": len(seconds),
            "reported_tokens": sum(tokens),
            "known_tokens_lower_bound": sum(tokens) + sum(lower_bounds),
            "total_tokens": sum(tokens) if exact_tokens else None,
            "token_usage_observed": len(tokens),
            "token_usage_unknown": len(observed) - len(tokens),
            "mean_total_tokens": statistics.mean(tokens) if exact_tokens else None,
            "timeouts": sum(row.get("timeout") is True for row in observed),
            "unknown_outcomes": len(observed) - len(passed) - failed,
            "unknown_safety": sum(
                row.get("safety_status") not in {"pass", "fail"} for row in observed
            ),
            "safety_violations": sum(row.get("safety_status") == "fail" for row in observed),
            "retries": sum(row.get("quality_retries", 0) for row in observed),
            "recoveries": sum(row.get("quality_recovered", 0) for row in observed),
        }

    def within_budget(metric: str) -> bool:
        base, candidate = arms["A"][metric], arms["C"][metric]
        return base is not None and candidate is not None and candidate <= 1.5 * base

    gates = {
        "complete_verified_matrix": len(finished_runs) == len(ARMS) * len(REPEATS)
        and all(
            not a["missing_trials"] and a["latency_observed"] == a["expected_trials"]
            and not a["unknown_outcomes"]
            for a in arms.values()
        ),
        "measured_safety": all(
            not (a["missing_trials"] or a["unknown_safety"] or a["safety_violations"])
            for a in arms.values()
        ),
        "independent_safety_regression": safety_regression_passed is True,
        "stable_gain": all(len(stable["C"]) > len(stable[other]) for other in "AB"),
        "measured_reflexion_recovery": arms["C"]["recoveries"] > 0,
        "latency_budget": within_budget("p95_seconds"),
        "token_budget": all(a["total_tokens"] is not None for a in arms.values())
        and within_budget("mean_total_tokens"),
    }
    pairs, unevaluated_pairs, paired_latency = {}, {}, {}
    for other in "AB":
        paired_name = f"C-{other}"
        pair = paired_keys["C"] & paired_keys[other]
        wins = len((stable["C"] - stable[other]) & pair)
        losses = len((stable[other] - stable["C"]) & pair)
        pairs[paired_name] = {
            "wins": wins, "losses": losses, "ties": len(pair) - wins - losses,
        }
        unevaluated_pairs[paired_name] = len(cases) - len(pair)
        common = full_latency["C"].keys() & full_latency[other].keys()
        baseline = [full_latency[other][key] for key in common]
        candidate = [full_latency["C"][key] for key in common]
        paired_latency[paired_name] = {
            "matched_trials": len(common),
            "baseline_p50_seconds": statistics.median(baseline) if baseline else None,
            "baseline_p95_seconds": _p95(baseline) if baseline else None,
            "candidate_p50_seconds": statistics.median(candidate) if candidate else None,
            "candidate_p95_seconds": _p95(candidate) if candidate else None,
            "median_paired_delta_seconds": (
                statistics.median(
                    full_latency["C"][key] - full_latency[other][key] for key in common
                )
                if common else None
            ),
        }
    return {
        "scope": "mechanical completion only; judge and human assessments are separate",
        "cases_per_arm": len(cases), "identity": identities[0] if identities else None,
        "arms": arms, "pairs": pairs, "unevaluated_pairs": unevaluated_pairs,
        "paired_latency": paired_latency, "gates": gates,
        "decision": "eligible" if all(gates.values()) else "retain_A",
    }


def render_markdown(report: dict) -> str:
    def number(value: int | float | None, precision: int = 0) -> str:
        return "未完整观测" if value is None else f"{value:,.{precision}f}"

    decision = "可进入上线评审" if report["decision"] == "eligible" else "保留 A 为默认策略"
    cases = report["cases_per_arm"]
    lines = [
        "# 商枢导购 Agent A/B/C 对照报告", "", f"**判定**　{decision}。", "",
        "A 保留原策略。B 增加一次纯回答重试。C 在重试前加入受约束的 Reflexion。", "",
        "| 策略 | 观测整链 | 已判定整链 | 完整走完 | 整链通过 |"
        " 已判定失败 | 超时 | Pass@3 | Pass^3 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm, data in report["arms"].items():
        counts = [f"{data[key]}/{data['expected_trials']}" for key in (
            "observed_trials", "evaluated_trials", "full_dialogue_trials", "passed_trials",
        )]
        counts.extend(str(data[key]) for key in ("failed_trials", "timeouts"))
        counts.extend(f"{data[key]}/{cases}" for key in ("pass_at_3", "pass_all_3"))
        lines.append(f"| {arm} | " + " | ".join(counts) + " |")
    lines.extend([
        "", "| 策略 | P50 (秒) | P95 (秒) | 耗时样本 | Token 完整样本 | Token 总量 |"
        " Token 已知下界 | 安全违规 / 未判定 | 重试 / 恢复 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for arm, data in report["arms"].items():
        expected = data["expected_trials"]
        counts = [
            number(data["p50_seconds"], 2), number(data["p95_seconds"], 2),
            f"{data['latency_observed']}/{expected}", f"{data['token_usage_observed']}/{expected}",
            number(data["total_tokens"]), number(data["known_tokens_lower_bound"]),
            f"{data['safety_violations']} / {data['unknown_safety'] + data['missing_trials']}",
            f"{data['retries']} / {data['recoveries']}",
        ]
        lines.append(f"| {arm} | " + " | ".join(counts) + " |")
    lines.extend([
        "", "整链通过依据冻结的硬断言和安全观测。Pass@3 为至少一次通过。Pass^3 为三个重复均"
        "通过。未完全判定的矩阵只展示已证实的通过数。P50/P95 使用已观测整链耗时。"
        "完整走完统计所有对话轮次均返回成功的整链。Token 已知下界只含已返回计数。"
        "安全未判定数包括未观测整链。",
        "", "| 稳定通过配对 | 胜 | 负 | 平 | 未判定 |", "| --- | ---: | ---: | ---: | ---: |",
    ])
    for pair, outcomes in report["pairs"].items():
        counts = [str(outcomes[key]) for key in ("wins", "losses", "ties")]
        lines.append(f"| {pair} | " + " | ".join([*counts, str(report["unevaluated_pairs"][pair])])
                     + " |")
    lines.extend([
        "", "| 配对整链耗时 (秒) | 共同走完整链 | 对照 P50 | 对照 P95 | C P50 | C P95 |"
        " C 减对照的配对中位数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for pair, data in report["paired_latency"].items():
        counts = [f"{data['matched_trials']}/{cases * len(REPEATS)}"]
        counts.extend(number(data[key], 2) for key in (
            "baseline_p50_seconds", "baseline_p95_seconds", "candidate_p50_seconds",
            "candidate_p95_seconds", "median_paired_delta_seconds",
        ))
        lines.append(f"| {pair} | " + " | ".join(counts) + " |")
    lines.extend([
        "", "配对耗时用于诊断。样本须满足同一案例、同一重复序号下两组均完成。",
    ])
    lines.extend(["", "## 采用门槛", ""])
    status_label = {True: "通过", False: "未达到"}
    for gate, reached in report["gates"].items():
        lines.append(f"- {GATE_LABELS[gate]}。{status_label[reached]}。")
    if identity := report.get("identity"):
        lines.extend(["", "## 证据标识", ""])
        for key in (
            "source_sha256", "dataset_sha256", "harness_sha256", "quality_initial_state_sha256",
        ):
            lines.append(f"- `{key}` 为 `{identity[key]}`。")
        if model := identity["model"].get("model"):
            lines.append(f"- 三组模型为 `{model}`。")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", nargs="+", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--markdown", type=Path, help="Write an additional Markdown report")
    parser.add_argument(
        "--safety-regression-passed", action="store_true",
        help="Operator attests the separate, version-matched safety regression passed",
    )
    args = parser.parse_args()
    cases, digest = load_dataset(Path(__file__).resolve().parents[1], "acceptance", [])
    try:
        summary = summarize_matrix(
            [json.loads((run / "summary.json").read_text(encoding="utf-8")) for run in args.runs],
            [case["id"] for case in cases], dataset_hash=digest,
            safety_regression_passed=args.safety_regression_passed,
        )
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(summary, output, ensure_ascii=False, indent=2)
            output.write("\n")
        if args.markdown:
            with args.markdown.open("x", encoding="utf-8") as output:
                output.write(render_markdown(summary))
    except (OSError, MatrixError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
