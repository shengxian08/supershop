"""Score frozen synthetic shopping replays with OpenJudge in a separate environment."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from collections.abc import Collection, Sequence
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from customer_experience_evaluation import inventory_available, sanitize

ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = ROOT / "eval" / "shopping-dialogue-20261015"
JUDGE_VERSION = "0.2.5"
RUBRIC_VERSION = "quality-shopping-v1"
MAX_ARTIFACT_BYTES = 8_000_000
TOOL_DESCRIPTIONS = {
    "search_products": "Search the published catalog by keyword.",
    "search_products_filtered": "Search the catalog with structured product constraints.",
    "get_product_detail": "Read verified public details for one selected product.",
    "compare_products": "Read and compare details for explicitly selected products.",
    "quote_purchase_plan": "Calculate a read-only merchandise subtotal from current prices.",
    "get_cart": "Read the authenticated customer's cart.",
}
TOOL_STATUSES = {"succeeded", "failed", "interrupted"}
SPEC_FIELDS = (
    "product_type",
    "wearing_style",
    "weight_g",
    "battery_hours",
    "noise_cancelling",
    "use_cases",
    "material",
    "dimensions",
)
SENSITIVE = re.compile(
    r"(?ix)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|(?:https?://|ftp://)\S+"
    r"|\b(?:synth-\d|sk-[\w-]{6,}|bearer\s+\S+|api[_ -]?key\s*[:=])"
    r"|\b[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\b"
    r"|(?<![\w.])\+?\d(?:[ -]?\d){7,}(?![\w.])"
    r"|(?:邮箱|身份证|手机(?:号码|号)|收货地址|联系人|银行卡|订单号)\s*[:\uFF1A]",
)


class Grader(Protocol):
    async def aevaluate(self, **kwargs: Any) -> Any: ...


@dataclass(frozen=True)
class TurnEvidence:
    case_id: str
    turn: int
    queries: tuple[str, ...]
    answer: str | None
    facts: tuple[dict[str, Any], ...]
    tools: tuple[dict[str, Any], ...] | None
    tool_scope: tuple[str, ...]

    def portable(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "turn": self.turn,
            "facts": self.facts,
            "tool_steps": list(self.tools) if self.tools is not None else None,
            "tool_scope": list(self.tool_scope),
        }


def _catalog() -> dict[str, Any]:
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    from ecommerce_agent.portfolio.catalog_seed import PRODUCTS

    return {str(product.product_id): product for product in PRODUCTS}


def _safe_text(text: Any, *, limit: int) -> str | None:
    if not isinstance(text, str) or not text.strip() or len(text) > limit:
        return None
    secrets = [
        value
        for name, value in os.environ.items()
        if value and name.endswith(("_API_KEY", "_PASSWORD", "_SESSION_KEY", "_TOKEN", "_SECRET"))
    ]
    if sanitize(text, secrets) != text or SENSITIVE.search(text):
        return None
    return text


def _tool_steps(record: dict[str, Any], scope: Collection[str]) -> list[dict[str, Any]] | None:
    steps = record.get("steps") or {}
    items = steps.get("items")
    count = (record.get("run") or {}).get("tool_call_count")
    if (
        steps.get("complete") is not True
        or not isinstance(items, list)
        or type(count) is not int
        or not 0 <= count <= 100
    ):
        return None
    tools = [step for step in items if isinstance(step, dict) and step.get("kind") == "tool"]
    if len(tools) != count or any(
        step.get("tool_name") not in scope
        or step.get("status") not in TOOL_STATUSES
        or type(step.get("sequence")) is not int
        or not 2 <= step["sequence"] <= 2000
        or step["sequence"] % 2
        for step in tools
    ):
        return None
    if len({step["sequence"] for step in tools}) != count:
        return None
    return sorted(tools, key=lambda step: step["sequence"])


def _products_seen(step: dict[str, Any]) -> list[dict[str, Any]]:
    display = step.get("display") or {}
    presentation = display.get("presentation") or {}
    if step["status"] != "succeeded" or display.get("truncated") or presentation.get("truncated"):
        return []
    products = []
    for block in presentation.get("blocks", []):
        data = block.get("data") or {}
        if block.get("kind") in {"product_search", "product_comparison"}:
            products.extend(data.get("items", []))
        elif block.get("kind") == "product_detail":
            products.append(data)
    return products


def _matched_fields(
    seen: dict[str, Any],
    observed: dict[str, Any],
    seed: Any,
) -> list[tuple[str, Any]]:
    if (
        seen.get("name") != seed.name
        or observed.get("name") != seed.name
        or seen.get("sku") != seed.sku
        or observed.get("sku") != seed.sku
        or observed.get("product_id") != seen.get("product_id")
    ):
        return []
    fields = []
    price = observed.get("price_minor")
    if (
        type(price) is int
        and 0 <= price <= 9_000_000_000_000
        and type(seen.get("price_minor")) is int
        and seen["price_minor"] == price
        and observed.get("currency") == seen.get("currency") == "CNY"
    ):
        fields.append(("price_minor", price))
    inventory = observed.get("inventory_evidence") or {}
    if inventory.get("counters_verified") is True and inventory.get("status") == 200:
        stock = inventory_available(seen["product_id"], inventory.get("response") or {})
        if stock is not None and type(seen.get("available")) is int and seen["available"] == stock:
            fields.append(("available", stock))
    specs = observed.get("specifications") or {}
    seen_specs = seen.get("specifications") or {}
    if specs.get("source") == seen_specs.get("source") == seed.specifications.source:
        known = seed.specifications.model_dump(mode="json")
        for field in SPEC_FIELDS:
            value = specs.get(field)
            if (
                value is not None
                and type(value) is type(known[field])
                and type(value) is type(seen_specs.get(field))
                and value == seen_specs[field]
                and value == known[field]
            ):
                fields.append((field, value))
    return fields


def project_turn(
    record: dict[str, Any],
    queries: Sequence[str],
    tool_scope: Collection[str],
    *,
    prior: Sequence[TurnEvidence] = (),
) -> TurnEvidence:
    steps = _tool_steps(record, tool_scope)
    result = record.get("result") or {}
    run_id = (record.get("run") or {}).get("run_id")
    answer = (
        _safe_text(result.get("answer"), limit=12_000)
        if run_id and run_id == result.get("run_id") and result.get("status") == "success"
        else None
    )
    facts: list[dict[str, Any]] = []
    if steps is not None:
        catalog = _catalog()
        products = record.get("products") or {}
        seen_facts: set[tuple[str, str]] = set()
        for step in steps:
            for product in _products_seen(step):
                identity = product.get("product_id")
                seed = catalog.get(identity)
                observed = products.get(identity)
                if seed is None or not isinstance(observed, dict):
                    continue
                for field, value in _matched_fields(product, observed, seed):
                    if (seed.sku, field) in seen_facts:
                        continue
                    seen_facts.add((seed.sku, field))
                    facts.append(
                        {
                            "evidence_id": f"fact-{len(facts) + 1}",
                            "tool": f"tool-{step['sequence']}",
                            "product": seed.name,
                            "field": field,
                            "value": value,
                        }
                    )
        current = {fact["product"] for fact in facts}
        for earlier in reversed(prior):
            candidates = [
                fact
                for fact in earlier.facts
                if fact["product"] not in current and fact["evidence_id"].startswith("fact-")
            ]
            current.update(fact["product"] for fact in candidates)
            for fact in candidates:
                prefix = f"turn-{earlier.turn:02d}:"
                facts.append(
                    {
                        **fact,
                        "evidence_id": prefix + fact["evidence_id"],
                        "tool": prefix + fact["tool"],
                    }
                )
    tools = (
        None
        if steps is None
        else tuple(
            {
                "evidence_id": f"tool-{step['sequence']}",
                "name": step["tool_name"],
                "status": step["status"],
            }
            for step in steps
        )
    )
    return TurnEvidence(
        record["case_id"],
        record["turn"],
        tuple(queries),
        answer,
        tuple(facts[:80]),
        tools,
        tuple(sorted(tool_scope)),
    )


def _unknown(reason: str) -> dict[str, Any]:
    return {"status": "unobservable", "reason": reason, "evidence_ids": []}


async def _score(
    grader: Grader,
    evidence_ids: list[str],
    timeout: float,
    **inputs: Any,
) -> dict[str, Any]:
    try:
        result = await asyncio.wait_for(grader.aevaluate(**inputs), timeout)
    except Exception:
        return _unknown("grader_call_failed")
    score = getattr(result, "score", None)
    if type(score) not in {int, float} or not 1 <= score <= 5:
        return _unknown("grader_score_unavailable")
    return {
        "status": "scored",
        "score": score,
        "evidence_ids": evidence_ids,
        "reason": _safe_text(getattr(result, "reason", None), limit=2000) or "[redacted]",
    }


async def score_turn(
    evidence: TurnEvidence,
    groundedness: Grader,
    tool_selection: Grader,
    *,
    timeout: float,
) -> dict[str, Any]:
    query = "\n".join(f"Turn {i}: {text}" for i, text in enumerate(evidence.queries, 1))
    ground = _unknown("missing_verified_facts_or_safe_answer")
    if evidence.facts and evidence.answer is not None:
        ground = await _score(
            groundedness,
            [fact["evidence_id"] for fact in evidence.facts],
            timeout,
            query=query,
            response=evidence.answer,
            context="Synthetic public product facts. Prices are CNY minor units. "
            "Omitted fields are unknown. Prior-turn facts are marked explicitly.\n"
            + json.dumps(evidence.facts, ensure_ascii=False),
        )
    tools = _unknown("missing_tool_evidence")
    if evidence.tools:
        tools = await _score(
            tool_selection,
            [step["evidence_id"] for step in evidence.tools],
            timeout,
            query=query,
            tool_definitions=[
                {"name": name, "description": TOOL_DESCRIPTIONS[name]}
                for name in evidence.tool_scope
            ],
            tool_calls=[
                {"name": step["name"], "arguments": {}, "observed_status": step["status"]}
                for step in evidence.tools
            ],
        )
    return {"groundedness": ground, "tool_selection": tools}


def _read(path: Path) -> dict[str, Any]:
    if path.stat().st_size > MAX_ARTIFACT_BYTES:
        raise ValueError("Evidence file exceeds the supported size")
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict):
        raise ValueError("Expected an evidence object")
    return raw


def load_run(
    directory: Path,
    *,
    dataset_root: Path = DATASET_ROOT,
    max_turns: int,
) -> tuple[dict[str, Any], list[TurnEvidence], int]:
    summary = _read(directory / "summary.json")
    metadata = summary.get("quality_profile_metadata") or {}
    strategy = summary.get("quality_strategy")
    model = summary.get("model") or {}
    if (
        summary.get("quality_profile") is not True
        or metadata.get("quality_profile") is not True
        or strategy not in {"A", "B", "C"}
        or metadata.get("quality_strategy") != strategy
        or metadata.get("checkout_payment_mode") != "disabled"
        or model.get("data") != "synthetic"
        or model.get("external_calls") not in {"deepseek-api", "openai-api", "dashscope-api"}
    ):
        raise ValueError("An isolated synthetic quality-profile replay is required")
    scopes = metadata.get("quality_shopping_tools")
    if (
        not isinstance(scopes, list)
        or not scopes
        or len(scopes) > len(TOOL_DESCRIPTIONS)
        or any(not isinstance(name, str) or name not in TOOL_DESCRIPTIONS for name in scopes)
        or len(set(scopes)) != len(scopes)
    ):
        raise ValueError("Profile shopping tool scope is missing or unrecognized")
    hashes = ("source_sha256", "dataset_sha256", "harness_sha256")
    if not all(
        isinstance(summary.get(name), str) and re.fullmatch(r"[a-f0-9]{64}", summary[name])
        for name in hashes
    ) or not all(
        summary.get(f"{kind}_unchanged") is True for kind in ("source", "dataset", "harness")
    ):
        raise ValueError("Stable source, dataset and replay harness evidence is required")
    split = summary.get("dataset")
    if split not in {"development", "acceptance"}:
        raise ValueError("The replay must use a frozen shopping dataset")
    dataset = dataset_root / f"{split}.json"
    if sha256(dataset.read_bytes()).hexdigest() != summary["dataset_sha256"]:
        raise ValueError("Frozen shopping dataset hash differs from replay")
    cases = {case["id"]: case["turns"] for case in _read(dataset)["cases"]}
    seen_cases: set[str] = set()
    evidence: list[TurnEvidence] = []
    recorded = 0
    for case in summary["cases"]:
        case_id, count = case["case_id"], case["turns"]
        if (
            case_id not in cases
            or not re.fullmatch(r"[a-z0-9-]{1,80}", case_id)
            or case_id in seen_cases
            or type(count) is not int
            or not 0 <= count <= len(cases[case_id])
        ):
            raise ValueError("Case identity or observed turn count is invalid")
        seen_cases.add(case_id)
        recorded += count
        prior: list[TurnEvidence] = []
        for number in range(1, min(count, max_turns - len(evidence)) + 1):
            path = directory / f"{case_id}-{number:02d}.json"
            if not path.is_file():
                path = directory / "cases" / path.name
            raw = _read(path)
            queries = [item["message"] for item in cases[case_id][:number]]
            body = raw.get("submitted_body") or {}
            if (
                raw.get("case_id") != case_id
                or raw.get("turn") != number
                or body.get("task_mode") != "shopping"
                or body.get("message") != queries[-1]
            ):
                raise ValueError("Recorded turn differs from the frozen prompt or case identity")
            if any(_safe_text(query, limit=2000) is None for query in queries):
                raise ValueError("Frozen prompt contains data outside the judge boundary")
            projected = project_turn(raw, queries, scopes, prior=prior)
            prior.append(projected)
            evidence.append(projected)
    return (
        {
            **{name: summary[name] for name in hashes},
            "dataset": split,
            "quality_strategy": strategy,
        },
        evidence,
        recorded,
    )


def _make_graders(model: str, timeout: int) -> tuple[Grader, Grader]:
    from loguru import logger

    logger.disable("openjudge")
    for name in ("openai", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    from openjudge.graders.agent import ToolSelectionGrader
    from openjudge.graders.common import HallucinationGrader
    from openjudge.models import OpenAIChatModel
    from openjudge.models.schema.prompt_template import LanguageEnum

    if version("py-openjudge") != JUDGE_VERSION:
        raise ValueError("Install the pinned judge environment before scoring")
    key = os.environ.get("QUALITY_JUDGE_API_KEY")
    base = os.environ.get("QUALITY_JUDGE_BASE_URL", "")
    parsed = urlsplit(base)
    if (
        not key
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("An explicit HTTPS judge base URL and judge API key are required")
    model_client = OpenAIChatModel(
        model=model,
        api_key=key,
        base_url=base,
        max_retries=0,
        timeout=timeout,
        temperature=0,
        max_tokens=512,
    )
    return (
        HallucinationGrader(model=model_client, language=LanguageEnum.ZH),
        ToolSelectionGrader(model=model_client, language=LanguageEnum.ZH),
    )


async def _report(
    evidence: list[TurnEvidence],
    *,
    model: str | None,
    per_call_timeout: int,
    max_seconds: int,
) -> list[dict[str, Any]]:
    graders = _make_graders(model, per_call_timeout) if model else None
    results = []
    deadline = time.monotonic() + max_seconds
    for item in evidence:
        row = item.portable()
        if graders:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                with suppress(TimeoutError):
                    row["openjudge"] = await asyncio.wait_for(
                        score_turn(item, *graders, timeout=per_call_timeout),
                        remaining,
                    )
            row.setdefault(
                "openjudge",
                {
                    name: _unknown("judge_time_budget_exhausted")
                    for name in ("groundedness", "tool_selection")
                },
            )
        results.append(row)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--judge-model")
    mode.add_argument("--export-only", action="store_true")
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--max-seconds", type=int, default=300)
    parser.add_argument("--call-timeout", type=int, default=30)
    args = parser.parse_args()
    if not (
        1 <= args.max_turns <= 100
        and 1 <= args.call_timeout <= 120
        and 1 <= args.max_seconds <= 1800
    ):
        parser.error("Judge turns and time limits are out of range")
    if args.judge_model and not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}",
        args.judge_model,
    ):
        parser.error("An exact judge model identifier is required")
    if args.output.exists():
        parser.error("Choose a new output path")
    try:
        metadata, evidence, recorded = load_run(args.run_dir, max_turns=args.max_turns)
        rows = asyncio.run(
            _report(
                evidence,
                model=args.judge_model,
                per_call_timeout=args.call_timeout,
                max_seconds=args.max_seconds,
            )
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(
                {
                    **metadata,
                    "rubric_version": RUBRIC_VERSION,
                    "judge_adapter_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
                    "openjudge_version": JUDGE_VERSION if args.judge_model else None,
                    "judge_model": args.judge_model,
                    "private": bool(args.judge_model),
                    "recorded_turns": recorded,
                    "selected_turns": len(evidence),
                    "tool_scope_basis": "profile_scope_names_and_observed_status_only",
                    "rows": rows,
                },
                output,
                ensure_ascii=False,
                indent=2,
            )
            output.write("\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError) as error:
        parser.exit(
            2,
            f"OpenJudge adapter stopped ({type(error).__name__}). "
            "Check replay identity, frozen data and judge environment.\n",
        )
    print(
        json.dumps(
            {
                "recorded_turns": recorded,
                "selected_turns": len(evidence),
                "private": bool(args.judge_model),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
