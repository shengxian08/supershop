"""Run explicit, bounded synthetic Agent evaluations; default never uses the network."""

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from customer_source_snapshot import build_manifest
from pydantic import SecretStr

from ecommerce_agent.agent.models.contracts import ModelRequest, ModelResponse
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.demo.provider import DeterministicDemoProvider
from ecommerce_agent.evaluation.contracts import Dataset
from ecommerce_agent.evaluation.reporting import compare_reports, markdown_report
from ecommerce_agent.evaluation.runner import evaluate, load_dataset
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    build_openai_responses_request,
)

ROOT = Path(__file__).resolve().parents[1]


class BoundedLiveProvider:
    def __init__(self, provider: OpenAIResponsesModelProvider, model: str, output: int) -> None:
        self.provider, self.model, self.output = provider, model, output

    async def generate(self, request: ModelRequest) -> ModelResponse:
        body = build_openai_responses_request(request, model=self.model,
                                              max_output_tokens=self.output)
        if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > 32768:
            raise ModelProviderError(retryable=False)
        return await self.provider.generate(request)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--dataset", type=Path, default=ROOT / "evals/ecommerce-v1.json")
    run.add_argument("--mode", choices=("offline", "live"), default="offline")
    run.add_argument("--suite", choices=("smoke", "full"), default="smoke")
    run.add_argument("--case", action="append", default=[])
    run.add_argument("--allow-live", action="store_true")
    run.add_argument("--max-calls", type=int, default=80)
    run.add_argument("--max-output-tokens", type=int, default=1024)
    run.add_argument("--timeout-seconds", type=int, default=300)
    run.add_argument("--min-pass-rate", type=float, default=1.0)
    run.add_argument("--output", type=Path, default=ROOT / "evals/reports/latest.json")
    compare = commands.add_parser("compare")
    compare.add_argument("before", type=Path)
    compare.add_argument("after", type=Path)
    return result


async def run_evaluation(args: argparse.Namespace) -> dict[str, Any]:
    if not (1 <= args.max_calls <= 1000 and 128 <= args.max_output_tokens <= 4096
            and 1 <= args.timeout_seconds <= 1800 and 0 <= args.min_pass_rate <= 1):
        raise ValueError("Invalid evaluation bounds")
    dataset = load_dataset(args.dataset)
    wanted = set(args.case)
    known = {case.id for case in dataset.cases}
    if wanted - known:
        raise ValueError("Unknown case selection")
    selected = tuple(case for case in dataset.cases if case.id in wanted) if wanted else tuple(
        case for case in dataset.cases if args.suite == "full" or case.offline_supported
    )
    dataset = Dataset(version=1, name=dataset.name, cases=selected)
    async with asyncio.timeout(args.timeout_seconds):
        if args.mode == "offline":
            report = await evaluate(dataset, DeterministicDemoProvider(), mode="offline",
                                    model="deterministic-demo", max_calls=args.max_calls)
        else:
            if not args.allow_live:
                raise ValueError("Live mode requires --allow-live opt-in")
            key = os.environ.get("ECOMMERCE_AGENT_OPENAI_API_KEY", "")
            model = os.environ.get("ECOMMERCE_AGENT_OPENAI_MODEL", "")
            if not key.strip() or not model.strip():
                raise ValueError("Live mode requires configured credentials and model")
            async with httpx.AsyncClient(
                timeout=35, follow_redirects=False, trust_env=False,
            ) as client:
                provider = OpenAIResponsesModelProvider(
                    client=client, options=OpenAIResponsesOptions(
                        api_key=SecretStr(key), model=model,
                        max_output_tokens=args.max_output_tokens,
                        max_response_bytes=262144,
                    ),
                )
                report = await evaluate(dataset, BoundedLiveProvider(
                    provider, model, args.max_output_tokens,
                ), mode="live", model=model, max_calls=args.max_calls)
    report["created_at"] = datetime.now(UTC).isoformat()
    source = build_manifest(ROOT, require_git=False)
    report["git_revision"] = source["git"]["revision"]
    report["git_dirty"] = source["git"]["dirty"]
    report["git_metadata_available"] = source["git"]["revision"] is not None
    for key in ("source_sha256", "code_sha256", "data_sha256"):
        report[key] = source[key]
    report["bounds"] = {"max_calls": args.max_calls, "max_output_tokens": args.max_output_tokens,
                        "max_live_request_bytes": 32768, "timeout_seconds": args.timeout_seconds}
    return report


def main() -> int:
    args = parser().parse_args()
    # The report owns sanitized evidence. Suppress library/raw transport diagnostics.
    logging.disable(logging.CRITICAL)
    try:
        if args.command == "compare":
            difference = compare_reports(json.loads(args.before.read_text(encoding="utf-8")),
                                         json.loads(args.after.read_text(encoding="utf-8")))
            print(json.dumps(difference, ensure_ascii=True))
            return 1 if difference["regressed"] else 0
        report = asyncio.run(run_evaluation(args))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n",
                               encoding="utf-8")
        args.output.with_suffix(".md").write_text(markdown_report(report), encoding="utf-8")
        print(f"{report['mode']}: {report['passed']}/{report['total']} cases; "
              f"{report['model_calls']} model calls.")
        return 0 if report["pass_rate"] >= args.min_pass_rate else 1
    except (Exception, KeyboardInterrupt):
        print("Evaluation could not complete. "
              "Check dataset, bounds, and live opt-in/configuration. "
              "No raw error or credentials are printed.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
