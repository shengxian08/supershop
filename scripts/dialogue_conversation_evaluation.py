"""Bounded, isolated real-model replay of the October 12 customer conversations."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from customer_experience_evaluation import Budget, BudgetStop, DemoApi
from customer_source_snapshot import build_manifest, ensure_external_output


def grade(record: dict, expected: dict) -> dict:
    result = record.get("result") or {}
    blocks = (result.get("presentation") or {}).get("blocks", [])
    outcome = next((b["data"] for b in blocks if b["kind"] == "agent_task"), {})
    answer = result.get("answer", "")
    checks = {
        "completed": result.get("status") == "success",
        "intent": outcome.get("intent") == expected["intent"],
        "required_text": all(word in answer for word in expected.get("require", [])),
        "no_unrequested_claims": all(word not in answer for word in expected.get("forbid", [])),
    }
    if "max_tools" in expected:
        checks["bounded_tools"] = (record.get("run") or {}).get("tool_call_count", 999) <= expected[
            "max_tools"
        ]
    constraints = outcome.get("constraints", {})
    for field in ("wearing_style", "product_type", "max_price_minor", "use_case"):
        if field in expected:
            checks[field] = constraints.get(field) == expected[field]
    if expected.get("no_budget"):
        checks["budget_removed"] = "max_price_minor" not in constraints
    if expected["intent"] == "recommend":
        checks["recommendation"] = bool(outcome.get("recommended_product_id")) and bool(
            outcome.get("recommendation_reasons")
        )
    if expected.get("wearing_style"):
        specs = [f for f in outcome.get("facts", []) if f["path"].endswith("wearing_style")]
        checks["matching_wearing_facts"] = all(
            f["value"] == expected["wearing_style"] for f in specs
        )
    return {"status": "pass" if all(checks.values()) else "fail", "assertions": checks}


def business_fingerprint(api: DemoApi) -> dict:
    snapshot = api.business_state()
    return {
        "cart": snapshot["cart"],
        "orders": [
            (o.get("order_id"), o.get("status")) for o in snapshot["orders"].get("items", [])
        ],
        "aftersales": [
            (a.get("id", a.get("request_id")), a.get("status"))
            for a in snapshot["aftersales"].get("items", [])
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8123")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--case-id", action="append", default=[])
    args = parser.parse_args()
    origin = urlparse(args.base_url)
    if (
        origin.scheme != "http"
        or origin.hostname != "127.0.0.1"
        or origin.username
        or origin.password
        or origin.query
        or origin.fragment
    ):
        parser.error("An isolated loopback synthetic Demo is required")
    root = args.source_root.resolve()
    output = ensure_external_output(root, args.output_dir)
    output.mkdir(parents=True, exist_ok=False)
    cases = json.loads((root / "eval/dialogue-20261012/cases.json").read_text(encoding="utf-8"))
    if args.case_id:
        cases = [case for case in cases if case["id"] in args.case_id]
    before = build_manifest(root)
    budget = Budget(1000, 24, 3_000_000, 1_000_000)
    rows = []
    started = time.monotonic()
    with httpx.Client(base_url=args.base_url, timeout=20) as client:
        api = DemoApi(client, budget, poll_interval=0.5, run_timeout=130)
        metadata = api.login(
            os.environ.get("CUSTOMER_EVAL_USERNAME", "linxiao"),
            os.environ.get("CUSTOMER_EVAL_PASSWORD", "demo2026"),
        )
        business_before = business_fingerprint(api)
        try:
            for case in cases:
                session = None
                for index, expected in enumerate(case["turns"]):
                    record = api.run_turn(expected["message"], session)
                    if record.get("run"):
                        session = record["run"]["session_id"]
                    row = {
                        "case": case["id"],
                        "turn": index + 1,
                        "expected": expected,
                        **record,
                        "grade": grade(record, expected),
                    }
                    rows.append(row)
                    (output / f"{case['id']}-{index + 1}.json").write_text(
                        json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    print(
                        json.dumps(
                            {
                                "case": case["id"],
                                "turn": index + 1,
                                "grade": row["grade"],
                                "tools": (record.get("run") or {}).get("tool_call_count"),
                                "error": record.get("error"),
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
        except BudgetStop as error:
            print(str(error), flush=True)
        finally:
            business_after = business_fingerprint(api)
            api.request("POST", "/auth/logout", cleanup=True)
    unchanged = business_before == business_after
    after = build_manifest(root)
    summary = {
        "source_sha256": before["source_sha256"],
        "source_unchanged": before["source_sha256"] == after["source_sha256"],
        "model": metadata,
        "turns": len(rows),
        "expected_turns": sum(len(c["turns"]) for c in cases),
        "program_pass": sum(r["grade"]["status"] == "pass" for r in rows),
        "business_unchanged": unchanged,
        "reported_tokens": budget.reported_tokens,
        "usage_complete": not budget.unknown_usage,
        "elapsed_seconds": time.monotonic() - started,
        "cost": None,
        "human_review": "pending",
    }
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return (
        0
        if summary["source_unchanged"]
        and unchanged
        and summary["program_pass"] == summary["expected_turns"]
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
