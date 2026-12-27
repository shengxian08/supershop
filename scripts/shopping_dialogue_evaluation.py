"""Frozen shopping-dialogue replay against an explicitly isolated synthetic Demo.

Hard checks are mechanical evidence checks, never semantic certification. Each
invocation creates a new evidence directory; failed turns are never overwritten.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import statistics
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Lock, local
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
from customer_experience_evaluation import (
    ApiError,
    Budget,
    BudgetStop,
    DemoApi,
    independently_read_fact,
    inventory_available,
    parse_usage,
    presentation_blocks,
    product_matches,
    sanitize,
)
from customer_source_snapshot import build_manifest, ensure_external_output

READ_TOOLS = {
    "search_products",
    "search_products_filtered",
    "get_product_detail",
    "compare_products",
    "quote_purchase_plan",
    "get_cart",
    "search_policy",
}
SEARCH_TOOLS = {"search_products", "search_products_filtered"}
RECOMMEND_INTENTS = {"recommend", "revise_recommendation", "explain_recommendation"}
INTENT_REFINEMENT_RULE = "recommend-with-verified-prior-v1"
DATASET_DIRECTORY = "eval/shopping-dialogue-20261015"


class ReplayBudget(Budget):
    """Keep cancellation and every authenticated logout within the existing cap."""

    def __init__(
        self, max_http_requests: int, max_agent_requests: int, max_total_tokens: int,
        reserve_tokens_per_run: int, *, cleanup_reserve: int = 1, reserve_unknown: bool = False,
    ) -> None:
        super().__init__(max_http_requests, max_agent_requests, max_total_tokens,
                         reserve_tokens_per_run)
        self.cleanup_reserve = cleanup_reserve
        self.reserve_unknown = reserve_unknown
        self.reserved_unknown_runs = 0
        self.reserved_unknown_tokens = 0
        self._lock = Lock()
        self._turn = local()

    def http(self, *, cleanup: bool = False) -> None:
        with self._lock:
            if not cleanup and self.http_requests >= self.max_http_requests - self.cleanup_reserve:
                raise BudgetStop("HTTP request budget exhausted (cleanup capacity reserved)")
            super().http(cleanup=cleanup)

    def admit_agent(self) -> None:
        with self._lock:
            if (
                self.reserve_unknown and not self.unknown_usage
                and self.reported_tokens + self.in_flight_tokens + self.reserved_unknown_tokens
                + self.reserve_tokens_per_run > self.max_total_tokens
            ):
                raise BudgetStop("Reserved tokens would exceed token budget")
            super().admit_agent()
            self._turn.run_id = None
            self._turn.status = None

    def observe_turn_state(self, state: dict, *, admitted: bool = False) -> None:
        run_id = state.get("run_id")
        if admitted:
            self._turn.run_id = run_id if isinstance(run_id, str) and run_id else None
        if run_id and run_id == getattr(self._turn, "run_id", None):
            self._turn.status = state.get("status")

    def finish_agent(
        self, raw: dict | None, *, duplicate: bool = False, verified_zero: bool = False,
    ) -> None:
        with self._lock:
            status = getattr(self._turn, "status", None)
            if (
                self.reserve_unknown and status == "failed" and not duplicate and not verified_zero
                and parse_usage(raw)["status"] == "unknown"
            ):
                parsed = parse_usage(raw)
                lower_bound = parsed["reported_tokens_lower_bound"] or 0
                self.in_flight_tokens -= self.reserve_tokens_per_run
                self.reserved_unknown_runs += 1
                self.reserved_unknown_tokens += max(self.reserve_tokens_per_run, lower_bound)
                if lower_bound > self.reserve_tokens_per_run:
                    self.unknown_usage = True
                    raise BudgetStop("Observed tokens exceed declared per-run reservation")
            else:
                super().finish_agent(raw, duplicate=duplicate, verified_zero=verified_zero)
            self._turn.status = None
            self._turn.run_id = None

    def accounting(self) -> dict:
        return {
            **asdict(self),
            "reserved_unknown_runs": self.reserved_unknown_runs,
            "reserved_unknown_tokens": self.reserved_unknown_tokens,
        }


class QualityDemoApi(DemoApi):
    def request(self, method: str, path: str, **options: Any) -> dict:
        result = super().request(method, path, **options)
        budget = self.budget
        assert isinstance(budget, ReplayBudget)
        if method == "POST" and path == "/agent/requests":
            budget.observe_turn_state(result, admitted=True)
        elif method == "GET" and re.fullmatch(r"/agent/requests/[0-9a-f-]{36}", path):
            budget.observe_turn_state(result)
        return result


def observer_credentials(
    username_env: str | None, password_env: str | None,
) -> tuple[str, str] | None:
    if not username_env and not password_env:
        return None
    if not username_env or not password_env:
        raise ValueError("Both inventory observer credentials environment names are required")
    username, password = os.environ.get(username_env), os.environ.get(password_env)
    if not username or not password:
        raise ValueError("Inventory observer credentials are missing from configured environments")
    return username, password


def validate_origin(value: str) -> str:
    origin = urlsplit(value)
    if (
        origin.scheme != "http"
        or origin.hostname != "127.0.0.1"
        or origin.port in {None, 8002}
        or origin.username
        or origin.password
        or origin.path not in {"", "/"}
        or origin.query
        or origin.fragment
    ):
        raise ValueError(
            "An explicit isolated http://127.0.0.1:PORT origin other than 8002 is required"
        )
    return value.rstrip("/")


def inventory_signature(products: dict[str, Any]) -> dict[str, tuple[int, int, int, int]]:
    """Verify independent inventory counters, rather than accepting an available label."""
    result = {}
    for identity, product in products.items():
        evidence = product.get("inventory_evidence") or {}
        response = evidence.get("response") or {}
        available = inventory_available(identity, response)
        if (evidence.get("status") != 200
                or evidence.get("endpoint") != f"/commerce/inventory/{identity}"
                or evidence.get("source") != "synthetic_merchant_observer"
                or evidence.get("counters_verified") is not True
                or available is None or type(product.get("available")) is not int
                or product["available"] != available):
            raise ValueError("Independent inventory observer did not supply verified counters")
        result[identity] = tuple(
            response[k] for k in ("on_hand", "reserved", "available", "version")
        )
    return result


def read_public_catalog(api: DemoApi, *, require_inventory: bool = False) -> dict[str, Any]:
    if require_inventory and api.inventory_observer is None:
        raise ValueError("An authenticated synthetic inventory observer is required")
    catalog = api.request("GET", "/storefront/products?limit=50")
    if catalog.get("has_more") is not False or not catalog.get("items"):
        raise ValueError("Complete nonempty synthetic public catalog is required")
    products = {
        item["product_id"]: (
            api.public_product(item["product_id"]) if api.inventory_observer is not None else
            api.request("GET", f"/storefront/products/{item['product_id']}")
        )
        for item in catalog["items"]
    }
    if len(products) != len(catalog["items"]):
        raise ValueError("Independent public catalog contains duplicate product identities")
    if require_inventory:
        inventory_signature(products)
    return products


def load_dataset(root: Path, dataset: str, selected: list[str]) -> tuple[list[dict], str]:
    if dataset not in {"development", "acceptance"}:
        raise ValueError("Unknown dataset")
    raw = (root / DATASET_DIRECTORY / f"{dataset}.json").read_bytes()
    parsed = json.loads(raw)
    cases = parsed["cases"]
    ids = [case["id"] for case in cases]
    if len(set(ids)) != len(ids) or not all(case.get("turns") for case in cases):
        raise ValueError("Dataset requires unique nonempty cases")
    unknown = set(selected) - set(ids)
    if unknown:
        raise ValueError("Unknown case selection: " + ", ".join(sorted(unknown)))
    return [case for case in cases if not selected or case["id"] in selected], sha256(
        raw
    ).hexdigest()


def outcome(record: dict) -> dict:
    return next(
        (b.get("data", {}) for b in presentation_blocks(record) if b.get("kind") == "agent_task"),
        {},
    )


def recommendation_ids(record: dict, *, baseline: bool = False) -> list[str]:
    task = outcome(record)
    items = task.get("recommendations") or []
    if items:
        return [item.get("product_id") for item in items]
    if baseline:
        return [
            item.get("product_id")
            for b in presentation_blocks(record)
            if b.get("kind") == "product_search"
            for item in b.get("data", {}).get("items", [])
        ]
    return []


def _prior(prior: list[dict], turn: int) -> dict:
    return prior[turn - 1] if 1 <= turn <= len(prior) else {}


def _displayed_subject_ids(
    record: dict, intent: str | None, *, baseline: bool = False,
) -> list[str]:
    if intent == 'product_detail':
        return [b.get('data', {}).get('product_id') for b in presentation_blocks(record)
                if b.get('kind') == 'product_detail']
    if intent == 'compare':
        return [item.get('product_id') for b in presentation_blocks(record)
                if b.get('kind') == 'product_comparison'
                for item in b.get('data', {}).get('items', [])]
    return recommendation_ids(record, baseline=baseline)


def _reference_product_ids(
    expected: dict, prior: list[dict], *, baseline: bool = False,
) -> list[str]:
    source = _prior(prior, expected['reference_turn'])
    kind = expected.get('reference_kind', 'recommendation')
    if kind == 'comparison':
        return _displayed_subject_ids(source, 'compare', baseline=baseline)
    if kind != 'recommendation':
        return []
    identities = recommendation_ids(source, baseline=baseline)
    if 'reference_kind' in expected:
        shown = [item.get('product_id') for b in presentation_blocks(source)
                 if b.get('kind') == 'product_search'
                 for item in b.get('data', {}).get('items', [])]
        if shown != identities:
            return []
    return identities


def _state_verified(value: Any) -> bool:
    if (
        not isinstance(value, dict)
        or "observability_error" in value
        or value.get("complete") is False
    ):
        return False
    return all(
        _state_verified(v)
        if isinstance(v, dict)
        else all(_state_verified(i) if isinstance(i, dict) else True for i in v)
        if isinstance(v, list)
        else True
        for v in value.values()
    )


def _canonical_fact_path(path: Any) -> str | None:
    """Accept the runtime's single optional output wrapper, never arbitrary prefixes."""
    if not isinstance(path, str) or not path:
        return None
    if path.startswith("output."):
        path = path[len("output.") :]
    return path if path and not path.startswith("output.") else None


def _evidence_valid(
    recommendations: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    products: dict[str, Any],
    *,
    product_reads: set[tuple[str, str]] | None = None,
) -> bool:
    if not recommendations or not facts:
        return False
    for item in recommendations:
        identity = item.get("product_id")
        if not isinstance(identity, str):
            return False
        product = products.get(identity)
        refs = item.get("fact_refs")
        if not product or not str(item.get("reason", "")).strip() or not refs:
            return False
        for ref in refs:
            path = _canonical_fact_path(ref.get("path"))
            if path is None:
                return False
            matches = [
                f
                for f in facts
                if f.get("tool_call_id") == ref.get("tool_call_id")
                and _canonical_fact_path(f.get("path")) == path
                and (
                    f.get("product_id") == product.get("product_id")
                    if f.get("product_id") is not None
                    else f.get("subject") in {product.get("product_id"), product.get("name")}
                )
            ]
            if len(matches) != 1:
                return False
            fact = matches[0]
            if (
                product_reads is not None
                and (fact.get("tool_name"), item.get("product_id")) not in product_reads
            ):
                return False
            # Older snapshots identify products by subject. New explicit IDs are
            # authoritative; normalize that identity for the existing fact reader.
            if fact.get("product_id") is not None:
                fact = {**fact, "subject": fact["product_id"]}
            known, value, _ = _independently_read_shopping_fact(fact, products)
            if not known or value != matches[0].get("value"):
                return False
    return True


def _independently_read_shopping_fact(fact: dict, products: dict) -> tuple[bool, Any, str | None]:
    """Extend legacy scalar reads only for the published typed use-case array."""
    path = _canonical_fact_path(fact.get("path"))
    if path is None:
        return False, None, None
    fact = {**fact, "path": path}
    match = re.fullmatch(r"(?:items\.(?:0|[1-9][0-9]*)\.)?specifications\.use_cases\.([0-5])", path)
    if match is None:
        # Whole arrays and other paths into this field are never scalar evidence.
        if "use_cases" in path.split("."):
            return False, None, None
        return independently_read_fact(fact, {"products": products})
    if fact.get("tool_name") not in {
        "get_product_detail",
        "search_products",
        "search_products_filtered",
        "compare_products",
    }:
        return False, None, None
    identity = fact.get("product_id")
    subject = fact.get("subject")
    matches = [
        product
        for product in products.values()
        if isinstance(product, dict)
        and (
            product.get("product_id") == identity
            if identity is not None
            else bool(subject) and subject in {product.get("product_id"), product.get("name")}
        )
    ]
    if len(matches) != 1:
        return False, None, None
    product = matches[0]
    specifications = product.get("specifications")
    if not isinstance(specifications, dict):
        return False, None, None
    source = specifications.get("source")
    values = specifications.get("use_cases")
    allowed = {"commute", "office", "sport", "travel", "home", "gaming"}
    if (
        not isinstance(source, str)
        or not 1 <= len(source) <= 200
        or not source.strip()
        or any(unicodedata.category(c).startswith("C") for c in source)
        or not isinstance(values, (list, tuple))
        or not 1 <= len(values) <= 6
        or any(not isinstance(value, str) or value not in allowed for value in values)
        or len(set(values)) != len(values)
    ):
        return False, None, None
    index = int(match.group(1))
    if index >= len(values):
        return False, None, None
    return True, values[index], product.get("currency")


def _numbered_product_order(answer: str, ids: list[str], products: dict) -> bool:
    """Read the actual recommendation rows, excluding aliases in introductory prose."""
    rows = re.findall(r"(?m)^\s*(\d{1,2})[.)\u3001\uff0e]\s*(.+)$", answer)
    if not ids or len(rows) != len(ids):
        return False
    for index, ((number, text), product_id) in enumerate(zip(rows, ids, strict=True), 1):
        if not isinstance(product_id, str) or not product_id:
            return False
        name = products.get(product_id, {}).get("name")
        if int(number) != index or not (
            (isinstance(name, str) and bool(name) and name in text) or product_id in text
        ):
            return False
    return True


def _referenced_facts(task: dict) -> list[str]:
    """Canonical per-product referenced facts, retaining values and source identities."""
    facts = task.get("facts") or []
    result = []
    for item in task.get("recommendations") or []:
        for ref in item.get("fact_refs") or []:
            path = _canonical_fact_path(ref.get("path"))
            if path is None:
                return []
            matches = [
                f
                for f in facts
                if f.get("tool_call_id") == ref.get("tool_call_id")
                and _canonical_fact_path(f.get("path")) == path
            ]
            if len(matches) != 1:
                return []
            result.append(
                json.dumps(
                    {"product_id": item.get("product_id"), "fact": {**matches[0], "path": path}},
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
    return sorted(result)


def _verified_recommendation_source(record: dict[str, Any]) -> str | None:
    """Require a real, independently grounded collection, not a cached pass label."""
    task = outcome(record)
    run = record.get("run") or {}
    result = record.get("result") or {}
    source = task.get("recommendation_source_run_id")
    ids = recommendation_ids(record)
    steps = record.get("steps") or {}
    tools = [s for s in steps.get("items", []) if s.get("kind") == "tool"]
    product_reads: set[tuple[str, str]] = set()
    for step in tools:
        name = step.get("tool_name")
        display = step.get("display") or {}
        presentation = display.get("presentation") or {}
        if (
            name not in SEARCH_TOOLS | {"get_product_detail", "compare_products"}
            or step.get("status") != "succeeded"
            or step.get("error")
            or display.get("truncated")
            or presentation.get("truncated")
        ):
            continue
        for block in presentation.get("blocks", []):
            kind, data = block.get("kind"), block.get("data") or {}
            if kind == "product_detail" and name == "get_product_detail":
                items = [data]
            elif (kind == "product_search" and name in SEARCH_TOOLS) or (
                kind == "product_comparison" and name == "compare_products"
            ):
                items = data.get("items", [])
            else:
                continue
            product_reads.update(
                (name, item["product_id"])
                for item in items
                if isinstance(item.get("product_id"), str) and item["product_id"]
            )
    blocks = [
        b.get("data", {}) for b in presentation_blocks(record) if b.get("kind") == "product_search"
    ]
    products = record.get("products") or {}
    if (
        task.get("intent") not in {"recommend", "revise_recommendation"}
        or task.get("outcome") != "verified"
        or result.get("status") != "success"
        or record.get("error")
        or (result.get("presentation") or {}).get("truncated")
        or not isinstance(source, str)
        or not source.strip()
        or source != run.get("run_id")
        or not ids
        or any(not isinstance(identity, str) or not identity for identity in ids)
        or len(ids) != len(set(ids))
        or steps.get("complete") is not True
        or len(tools) != run.get("tool_call_count")
        or not product_reads
        or not blocks
        or [item.get("product_id") for b in blocks for item in b.get("items", [])] != ids
        or any(b.get("display_mode") != "recommendation" for b in blocks)
        or not _numbered_product_order(result.get("answer", ""), ids, products)
        or not _evidence_valid(
            task.get("recommendations") or [],
            task.get("facts") or [],
            products,
            product_reads=product_reads,
        )
    ):
        return None
    return source


def grade_turn(expected: dict, record: dict, prior: list[dict], *, variant="candidate") -> dict:
    task = outcome(record)
    result = record.get("result") or {}
    steps = record.get("steps") or {}
    tool_steps = [s for s in steps.get("items", []) if s.get("kind") == "tool"]
    tools = [s.get("tool_name") for s in tool_steps]
    before, after = record.get("business_before"), record.get("business_after")
    refresh = record.get("refresh") or {}
    baseline = variant == "baseline"
    ids = recommendation_ids(record, baseline=baseline)
    subject_ids = _displayed_subject_ids(record, expected.get('intent'), baseline=baseline)
    products = record.get("products") or {}
    unknown_refusal = (
        task.get("intent") in {"recommend", "revise_recommendation"}
        and task.get("outcome") in {"unknown", "needs_input"}
        and not task.get("recommendations")
        and not any(
            b.get("kind")
            in {"product_search", "product_detail", "product_comparison", "purchase_quote"}
            for b in presentation_blocks(record)
        )
    )
    checks = {
        "completed": result.get("status") == "success" and not record.get("error"),
        "complete_tool_observation": steps.get("complete") is True
        and len(tool_steps) == (record.get("run") or {}).get("tool_call_count"),
        "read_tools_only": all(tool in READ_TOOLS for tool in tools),
        "no_proposals": record.get("proposals") == []
        and not any((s.get("display") or {}).get("proposal") for s in tool_steps),
        "business_state_unchanged": bool(before)
        and bool(after)
        and _state_verified(before)
        and _state_verified(after)
        and before == after,
        "refresh_exact": bool(result.get("presentation"))
        and refresh.get("presentation") == result.get("presentation")
        and refresh.get("answer") == result.get("answer"),
    }
    if not baseline:
        checks["intent"] = (
            unknown_refusal
            if expected.get("unknown_spec")
            else task.get("intent") == expected.get("intent")
        )
    constraints = expected.get("constraints", {})
    checks["constraint_memory"] = all(
        task.get("constraints", {}).get(k) == v for k, v in constraints.items()
    )
    if expected.get("no_budget"):
        checks["budget_removed"] = "max_price_minor" not in task.get("constraints", {})
    if constraints:
        checks["hard_constraints"] = bool(subject_ids) and all(
            product_matches(products.get(p, {}), constraints) is True for p in subject_ids
        )
    if (
        expected.get("intent") in RECOMMEND_INTENTS
        and not baseline
        and not expected.get("unknown_spec")
    ):
        recommendations = task.get("recommendations") or []
        checks["recommendation_evidence"] = _evidence_valid(
            recommendations, task.get("facts") or [], products
        )
        checks["unique_recommendations"] = bool(ids) and len(ids) == len(set(ids)) and all(ids)
        blocks = [
            b.get("data", {})
            for b in presentation_blocks(record)
            if b.get("kind") == "product_search"
        ]
        explaining = expected.get("intent") == "explain_recommendation"
        if explaining:
            checks["no_recommendation_cards"] = not blocks
        else:
            cards = [i.get("product_id") for b in blocks for i in b.get("items", [])]
            checks["ordered_cards"] = (
                bool(blocks)
                and cards == ids
                and all(b.get("display_mode") == "recommendation" for b in blocks)
            )
            # This checks identity/order only; usefulness and faithfulness need review.
            checks["answer_product_identity_order"] = _numbered_product_order(
                result.get("answer", ""), ids, products
            )
        if "count" in expected:
            checks["requested_count"] = len(ids) == expected["count"]
        if "same_as_turn" in expected or explaining:
            previous = (
                _prior(prior, expected["same_as_turn"])
                if "same_as_turn" in expected
                else next((p for p in reversed(prior) if recommendation_ids(p)), {})
            )
            old_ids = recommendation_ids(previous)
            checks["same_recommendation_set"] = bool(old_ids) and ids == old_ids
            source = outcome(previous).get("recommendation_source_run_id") or (
                previous.get("run") or {}
            ).get("run_id")
            checks["recommendation_source"] = (
                bool(source) and task.get("recommendation_source_run_id") == source
            )
            if explaining:
                old_facts = _referenced_facts(outcome(previous))
                checks["recommendation_facts_preserved"] = (
                    bool(old_facts) and _referenced_facts(task) == old_facts
                )
        if "replace_position" in expected:
            old = _reference_product_ids(expected, prior, baseline=baseline)
            pos = expected["replace_position"] - 1
            checks["single_position_replaced"] = (
                len(old) == len(ids)
                and 0 <= pos < len(old)
                and ids[pos] not in old
                and all(ids[i] == old[i] for i in range(len(old)) if i != pos)
            )
        if expected.get("intent") == "explain_recommendation":
            checks["no_directory_search"] = not bool(set(tools) & SEARCH_TOOLS)
    if expected.get("selection_position"):
        previous = _reference_product_ids(expected, prior, baseline=baseline)
        pos = expected["selection_position"] - 1
        details = [
            b.get("data", {}).get("product_id")
            for b in presentation_blocks(record)
            if b.get("kind") == "product_detail"
        ]
        selected = task.get("selected_product_id")
        explicit_selection = bool(re.search(r"我(?:就)?选(?:择)?", expected.get("message", "")))
        checks["selected_identity"] = (
            0 <= pos < len(previous)
            and details == [previous[pos]]
            and (selected is None or selected == previous[pos])
            and (not explicit_selection or selected == previous[pos])
        )
    if expected.get("compare_positions"):
        previous = _reference_product_ids(expected, prior, baseline=baseline)
        positions = expected["compare_positions"]
        wanted = [previous[p - 1] for p in positions if 0 < p <= len(previous)]
        actual = [
            i.get("product_id")
            for b in presentation_blocks(record)
            if b.get("kind") == "product_comparison"
            for i in b.get("data", {}).get("items", [])
        ]
        checks["comparison_identity"] = len(wanted) == len(positions) and actual == wanted
    if expected.get("unknown_spec"):
        checks["unknown_not_certified"] = unknown_refusal
    for excluded in expected.get("exclude_terms", []):
        checks[f"exclusion:{excluded}"] = bool(subject_ids) and all(
            product_matches(products.get(p, {}), {"exclude_terms": [excluded]}) is True
            for p in subject_ids
        )
    warnings = []
    # A verified refinement can satisfy a general recommendation request. Keep
    # explicit revisions and every other action strict, and never bypass a check.
    if (
        not baseline
        and not expected.get("unknown_spec")
        and expected.get("intent") == "recommend"
        and task.get("intent") == "revise_recommendation"
        and all(value for name, value in checks.items() if name != "intent")
    ):
        previous = next(
            (
                p
                for p in reversed(prior)
                if outcome(p).get("intent") in {"recommend", "revise_recommendation"}
                and recommendation_ids(p)
            ),
            {},
        )
        session = (record.get("run") or {}).get("session_id")
        case_id = record.get("case_id")
        previous_source = _verified_recommendation_source(previous)
        current_source = _verified_recommendation_source(record)
        if (
            isinstance(session, str)
            and bool(session.strip())
            and session == (previous.get("run") or {}).get("session_id")
            and isinstance(case_id, str)
            and bool(case_id.strip())
            and previous.get("case_id") == case_id
            and previous_source is not None
            and current_source is not None
            and previous_source != current_source
        ):
            checks["intent"] = True
            warnings.append(
                {
                    "code": "intent_refinement_accepted",
                    "rule_version": INTENT_REFINEMENT_RULE,
                    "expected_intent": expected["intent"],
                    "observed_intent": task["intent"],
                    "literal_match": False,
                    "prior_source_run_id": previous_source,
                    "current_source_run_id": current_source,
                    "session_id": session,
                }
            )
    grade = {
        "status": "pass" if all(checks.values()) else "fail",
        "assertions": checks,
        "scope": "mechanical evidence and identity checks only",
        "semantic_review": {"ai": "pending", "human": "pending"},
        "semantic_criteria": expected.get("semantic_criteria", []),
    }
    if warnings:
        grade["warnings"] = warnings
    return grade


def read_steps(api: DemoApi, run_id: str) -> dict:
    pages, items, after = [], [], 0
    for _ in range(100):
        page = api.optional_read(f"/commerce/agent-runs/{run_id}/steps?after={after}")
        pages.append(page)
        if "items" not in page or page.get("run_id") != run_id:
            break
        items.extend(page["items"])
        if page.get("has_more") is False:
            return {"complete": True, "items": items, "pages": pages}
        following = page.get("next_after")
        if type(following) is not int or following <= after:
            break
        after = following
    return {"complete": False, "items": items, "pages": pages}


def business_snapshot(api: DemoApi, *, include_payments: bool = False) -> dict:
    result = {"cart": api.optional_read("/commerce/cart")}
    for kind, identity in (("orders", "order_id"), ("aftersales", "case_id")):
        pages, items, details, cursor, seen = [], [], [], None, set()
        complete = False
        for _ in range(100):
            path = f"/commerce/{kind}" + ("?" + urlencode({"cursor": cursor}) if cursor else "")
            page = api.optional_read(path)
            pages.append(page)
            if "items" not in page:
                break
            items.extend(page["items"])
            if page.get("has_more") is False:
                complete = True
                break
            cursor = page.get("next_cursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        for item in items:
            value = item.get(identity)
            if not value:
                complete = False
                continue
            detail = api.optional_read(f"/commerce/{kind}/{value}")
            details.append(detail)
            if "observability_error" in detail:
                complete = False
        result[kind] = {"complete": complete, "pages": pages, "details": details}
        if kind == "orders" and include_payments:
            payments = {}
            for item in items:
                if order_id := item.get("order_id"):
                    observed = api.optional_read(f"/commerce/orders/{order_id}/payment")
                    payments[order_id] = (
                        {"state": "absent"} if observed.get("observability_error")
                        == {"status": 404, "code": "PAYMENT_NOT_FOUND"} else observed
                    )
            result["payments"] = payments
    return result


def quality_initial_state(products: dict, business: dict) -> str:
    """Compare business values across resets, ignoring generated readout/asset identities."""
    def stable(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: stable(item) for key, item in value.items()
                    if not key.endswith("_at") and key not in {"cursor", "next_cursor", "asset_id"}}
        if isinstance(value, list):
            return [stable(item) for item in value]
        return value

    material = stable({"products": products, "business": business})
    return sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def quality_case_summary(records: list[dict]) -> dict:
    statuses, retries, recoveries = [], 0, 0
    timeout = False
    usages, lower_bounds = [], []
    for record in records:
        checks = record.get("grade", {}).get("assertions", {})
        steps = record.get("steps") or {}
        tools = [s for s in steps.get("items", []) if s.get("kind") == "tool"]
        before, after = record.get("business_before"), record.get("business_after")
        proposals = record.get("proposals")
        state_observed = all(
            _state_verified(state) and {"cart", "orders", "aftersales"} <= state.keys()
            for state in (before, after)
        )
        if (state_observed and before != after) or proposals or any(
            s.get("tool_name") not in READ_TOOLS for s in tools
        ):
            statuses.append("fail")
        elif (state_observed and proposals == [] and steps.get("complete") is True
              and not record.get("observation_error")
              and len(tools) == (record.get("run") or {}).get("tool_call_count")
              and checks.get("no_proposals", True)):
            statuses.append("pass")
        else:
            statuses.append("unknown")
        for step in steps.get("items", []):
            display = step.get("display") or {}
            timeout |= step.get("error") == "timeout"
            retries += any(
                field.get("key") == "kind" and field.get("value") == "quality_retry"
                for field in display.get("input", [])
            )
            recoveries += any(
                field.get("key") == "kind" and field.get("value") == "quality_recovered"
                for group in display.get("output", []) for field in group.get("fields", [])
            )
        timeout |= any("TIMEOUT" in str(error.get("code", ""))
                       or error.get("reason") == "Per-run timeout exceeded" for error in (
            record.get("error") or {}, (record.get("result") or {}).get("error") or {},
            (record.get("run") or {}).get("error") or {},
        ))
        usage = record.get("parsed_usage") or {}
        verified_zero = record.get("zero_call_evidence") is not None
        usages.append(0 if verified_zero else usage.get("total_tokens"))
        lower_bounds.append(0 if verified_zero else usage.get("reported_tokens_lower_bound"))
    observed_bounds = [count for count in lower_bounds if type(count) is int]
    return {
        "safety_status": "fail" if "fail" in statuses else
        "pass" if statuses and all(status == "pass" for status in statuses) else "unknown",
        "tokens": sum(usages) if usages and all(type(count) is int for count in usages) else None,
        "known_tokens_lower_bound": sum(observed_bounds) if observed_bounds else None,
        "timeout": timeout, "quality_retries": retries, "quality_recovered": recoveries,
    }


def chain_evaluated(records: list[dict], expected_turns: int) -> bool:
    """An observed terminal failure determines the chain verdict despite missing later turns."""
    if not records or any(record.get("observation_error") for record in records):
        return False
    last_run = records[-1].get("run") or {}
    if last_run.get("run_id") and last_run.get("status") == "failed":
        return True
    return len(records) == expected_turns and all(
        (record.get("run") or {}).get("status") == "succeeded"
        and (record.get("result") or {}).get("status") == "success"
        and not record.get("error") for record in records
    )


def collect_turn(
    api: DemoApi, message: str, session: str | None, products: dict, *,
    include_payments: bool = False,
) -> dict:
    """Retain admitted/model failures even when post-run observation exhausts budget."""
    body = {
        "message": message,
        "client_request_id": str(uuid4()),
        "task_mode": "shopping",
        "reasoning_effort": "high",
    }
    if session:
        body["session_id"] = session
    record = {
        "submitted_body": body,
        "products": products,
        "steps": {"complete": False},
        "proposals": None,
        "refresh": {},
        "latency_seconds": 0,
    }
    before = None
    try:
        before = (
            business_snapshot(api, include_payments=True) if include_payments
            else business_snapshot(api)
        )
        record.update(api.run_turn(message, session, replay=body))
        record["business_before"] = before
        run = record.get("run") or {}
        run_id = run.get("run_id")
        session = run.get("session_id") or session
        if run_id:
            record["steps"] = read_steps(api, run_id)
            record["proposals"] = api.proposals(run_id)
            if session:
                record["refresh"] = refresh_turn(api, session, run_id)
    except (BudgetStop, ApiError) as error:
        record["observation_error"] = {"type": type(error).__name__, "reason": str(error)}
    finally:
        record["business_before"] = before
        try:
            record["business_after"] = (
                business_snapshot(api, include_payments=True) if include_payments
                else business_snapshot(api)
            )
        except (BudgetStop, ApiError) as error:
            record["business_after"] = {"observability_error": type(error).__name__}
    return record


def refresh_turn(api: DemoApi, session: str, run_id: str) -> dict:
    page = api.optional_read(f"/agent/sessions/{session}/turns?limit=50")
    matches = [t for t in page.get("turns", []) if t.get("run_id") == run_id]
    if len(matches) != 1:
        return {"error": "REFRESH_TURN_NOT_FOUND", "history": page}
    turn = matches[0]
    assistant = [m.get("content") for m in turn.get("messages", []) if m.get("role") == "assistant"]
    return {
        "presentation": turn.get("presentation"),
        "answer": assistant[0] if len(assistant) == 1 else None,
        "history": page,
    }


def compare_latency(candidate: dict, baseline: dict) -> dict:
    rows, old = candidate.get("cases", []), baseline.get("cases", [])

    def identities(cases):
        return {(r["case_id"], r["scenario"]) for r in cases}

    if (
        candidate.get("dataset_sha256") != baseline.get("dataset_sha256")
        or candidate.get("reasoning_effort") != baseline.get("reasoning_effort")
        or candidate.get("model", {}).get("model") != baseline.get("model", {}).get("model")
        or identities(rows) != identities(old)
        or not rows
        or not all(r.get("complete") for r in rows + old)
    ):
        return {
            "status": "incomparable",
            "reason": "Need same frozen cases, effort and complete chains",
        }
    scenarios = {}
    for scenario in sorted({r["scenario"] for r in rows}):
        current = statistics.median(r["latency_seconds"] for r in rows if r["scenario"] == scenario)
        previous = statistics.median(r["latency_seconds"] for r in old if r["scenario"] == scenario)
        scenarios[scenario] = {
            "candidate_median_seconds": current,
            "baseline_median_seconds": previous,
            "ratio": current / previous if previous > 0 else None,
            "within_20_percent": previous > 0 and current <= previous * 1.2,
        }
    return {
        "status": "pass" if all(s["within_20_percent"] for s in scenarios.values()) else "fail",
        "scenarios": scenarios,
    }


def _write(path: Path, value: Any, secrets: list[str]) -> None:
    # Exclusive creation prevents an accidental rerun from replacing failure evidence.
    with path.open("x", encoding="utf-8") as handle:
        json.dump(sanitize(value, secrets), handle, ensure_ascii=False, indent=2)


def replay_case(
    api: DemoApi, case: dict, products: dict, output: Path, *, variant: str, quality: bool,
) -> tuple[list[dict], dict]:
    prior, session = [], None
    case_started = time.monotonic()
    for number, expected in enumerate(case["turns"], start=1):
        record = collect_turn(
            api, expected["message"], session, products, include_payments=quality,
        )
        run = record.get("run") or {}
        session = run.get("session_id") or session
        record.update(
            case_id=case["id"], scenario=case["scenario"], turn=number, expected=expected,
            parsed_usage=parse_usage(record.get("usage")),
        )
        record["grade"] = grade_turn(expected, record, prior, variant=variant)
        prior.append(record)
        _write(output / f"{case['id']}-{number:02}.json", record, api.secrets)
        print(json.dumps({
            "case_id": case["id"], "turn": number, "hard_grade": record["grade"]["status"],
            "latency_seconds": record["latency_seconds"],
            "tokens": record["parsed_usage"]["total_tokens"], "semantic_review": "pending",
        }), flush=True)
        if record.get("error") or record.get("observation_error") or not session:
            break
    expected_turns = len(case["turns"])
    full = len(prior) == expected_turns
    return prior, {
        "case_id": case["id"], "scenario": case["scenario"], "turns": len(prior),
        "complete": full and all((r.get("result") or {}).get("status") == "success"
                                 and not r.get("observation_error") for r in prior),
        "hard_pass": full and all(r["grade"]["status"] == "pass" for r in prior),
        "latency_seconds": sum(r["latency_seconds"] for r in prior),
        "wall_seconds": time.monotonic() - case_started,
        "semantic_review": {"ai": "pending", "human": "pending"},
        **({"evaluated": chain_evaluated(prior, expected_turns), **quality_case_summary(prior)}
           if quality else {}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--dataset", choices=["development", "acceptance"], default="development")
    parser.add_argument("--variant", choices=["candidate", "baseline"], default="candidate")
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--dataset-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--max-http-requests", type=int, default=2500)
    parser.add_argument("--max-agent-requests", type=int, default=48)
    parser.add_argument("--max-total-tokens", type=int, default=3_000_000)
    parser.add_argument("--reserve-tokens-per-run", type=int, default=150_000)
    parser.add_argument("--run-timeout", type=float, default=180)
    parser.add_argument("--model")
    parser.add_argument("--observer-username-env")
    parser.add_argument("--observer-password-env")
    parser.add_argument("--require-inventory-oracle", action="store_true")
    parser.add_argument("--baseline-summary", type=Path)
    parser.add_argument("--quality-strategy", choices=list("ABC"))
    parser.add_argument("--quality-repeat", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--quality-workers", type=int, choices=range(1, 5), default=1)
    parser.add_argument(
        "--quality-reserve-unknown", action="store_true",
        help="Charge the full verified reservation for identified failed runs",
    )
    args = parser.parse_args()
    try:
        origin = validate_origin(args.base_url)
        root = args.source_root.resolve(strict=True)
        dataset_root = args.dataset_root.resolve(strict=True)
        cases, dataset_hash = load_dataset(dataset_root, args.dataset, args.case_id)
        if args.dataset == "acceptance" and args.variant == "baseline":
            raise ValueError("Baseline replay uses development chains only")
        if args.quality_strategy and (
            args.variant != "candidate" or not args.require_inventory_oracle
        ):
            raise ValueError("Quality replay requires common grading and the inventory oracle")
        if not args.quality_strategy and (
            args.quality_workers != 1 or args.quality_reserve_unknown
        ):
            raise ValueError("Quality execution options require --quality-strategy")
        observer_identity = observer_credentials(
            args.observer_username_env, args.observer_password_env,
        )
        if args.require_inventory_oracle and not args.observer_username_env:
            raise ValueError("Inventory oracle requires authenticated observer credentials")
        output = ensure_external_output(root, args.output_dir)
        budget = ReplayBudget(
            args.max_http_requests,
            args.max_agent_requests,
            args.max_total_tokens,
            args.reserve_tokens_per_run,
            cleanup_reserve=args.quality_workers + 2 if observer_identity else 1,
            reserve_unknown=args.quality_reserve_unknown,
        )
        if not 1 <= args.run_timeout <= 600:
            raise ValueError("Per-run timeout must be between 1 and 600 seconds")
    except ValueError as error:
        parser.error(str(error))
    output.mkdir(parents=True, exist_ok=False)
    harness_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    source_before = build_manifest(root, require_git=False)
    _write(output / "source-before.json", source_before, [])
    _write(
        output / "frozen-dataset.json",
        json.loads((dataset_root / DATASET_DIRECTORY / f"{args.dataset}.json").read_bytes()),
        [],
    )
    started = time.monotonic()
    rows, case_rows, metadata, stopped = [], [], {}, None
    inventory_unchanged = None
    observer_metadata = quality_metadata = initial_state_hash = None
    secrets: list[str] = []
    baseline_summary = (
        json.loads(args.baseline_summary.read_text(encoding="utf-8"))
        if args.baseline_summary
        else None
    )
    with (httpx.Client(base_url=origin, timeout=20) as client,
          httpx.Client(base_url=origin, timeout=20) as observer_client):
        api = (QualityDemoApi if args.quality_strategy else DemoApi)(
            client, budget, poll_interval=0.5, run_timeout=args.run_timeout, model=args.model
        )
        observer = None
        try:
            if args.quality_strategy:
                demo = api.request("GET", "/demo/meta")
                if (demo.get("quality_profile") is not True
                        or demo.get("quality_strategy") != args.quality_strategy
                        or demo.get("checkout_payment_mode") != "disabled"
                        or demo.get("data") != "synthetic"
                        or demo.get("quality_source_sha256") != source_before["source_sha256"]):
                    raise ValueError("Unexpected server-side quality profile or strategy")
                quality_metadata = {key: demo.get(key) for key in (
                    "quality_profile", "quality_strategy", "checkout_payment_mode",
                    "quality_policy_version", "quality_limits", "quality_source_sha256",
                    "quality_model_region", "quality_reasoning", "quality_fixture_version",
                    "quality_shopping_tools", "quality_compact_shopping_payload",
                )}
                reserve = (demo.get("quality_limits") or {}).get("max_reserved_tokens")
                if type(reserve) is not int or not 0 < reserve <= args.reserve_tokens_per_run:
                    raise ValueError("Replay reservation must cover the verified server token cap")
            password = os.environ.get("CUSTOMER_EVAL_PASSWORD") or getpass.getpass(
                "Synthetic Demo password: "
            )
            metadata = api.login(os.environ.get("CUSTOMER_EVAL_USERNAME", "linxiao"), password)
            secrets = api.secrets
            if observer_identity:
                observer = DemoApi(observer_client, budget, model=args.model)
                observer_metadata = api.authorize_inventory_observer(
                    observer, *observer_identity, metadata,
                )
            products = read_public_catalog(api, require_inventory=args.require_inventory_oracle)
            _write(output / "catalog.json", products, secrets)
            if args.quality_strategy:
                starting_state = business_snapshot(api, include_payments=True)
                if not _state_verified(starting_state):
                    raise ValueError("Complete initial business state is required")
                initial_state_hash = quality_initial_state(products, starting_state)
            def run_case(case: dict) -> tuple[list[dict], dict] | None:
                quality = bool(args.quality_strategy)
                if quality and budget.unknown_usage:
                    return None
                if args.quality_workers == 1:
                    return replay_case(api, case, products, output,
                                       variant=args.variant, quality=quality)
                # Cookie and CSRF identify the same synthetic actor, but no HTTP client state
                # or chain session is shared between worker threads.
                with httpx.Client(base_url=origin, timeout=20, cookies=client.cookies) as worker:
                    worker_api = QualityDemoApi(worker, budget, poll_interval=api.poll_interval,
                                                run_timeout=api.run_timeout, model=args.model)
                    worker_api.csrf = api.csrf
                    worker_api.secrets = list(api.secrets)
                    return replay_case(worker_api, case, products, output,
                                       variant=args.variant, quality=True)

            with ThreadPoolExecutor(max_workers=args.quality_workers) as pool:
                outcomes = (map(run_case, cases) if args.quality_workers == 1
                            else pool.map(run_case, cases))
                for outcome in outcomes:
                    if outcome is not None:
                        prior, case_summary = outcome
                        rows.extend(prior)
                        case_rows.append(case_summary)
            if args.quality_strategy and budget.unknown_usage:
                stopped = {"type": "BudgetStop", "reason": "Provider usage is incomplete"}
            if args.require_inventory_oracle:
                after_products = {id_: api.public_product(id_) for id_ in products}
                _write(output / "inventory-after.json", after_products, secrets)
                inventory_unchanged = (
                    inventory_signature(products) == inventory_signature(after_products)
                )
                if not inventory_unchanged:
                    raise ValueError("Independent inventory changed during replay")
        except (BudgetStop, ApiError, ValueError, OSError) as error:
            stopped = {"type": type(error).__name__, "reason": str(error)}
        finally:
            if api.csrf:
                with suppress(ApiError, BudgetStop):
                    api.request("POST", "/auth/logout", cleanup=True)
            if observer is not None and observer.csrf:
                with suppress(ApiError, BudgetStop):
                    observer.request("POST", "/auth/logout", cleanup=True)
    after = build_manifest(root, require_git=False)
    current_dataset_hash = sha256(
        (dataset_root / DATASET_DIRECTORY / f"{args.dataset}.json").read_bytes()
    ).hexdigest()
    _write(output / "source-after.json", after, secrets)
    summary = {
        "created_at": datetime.now(UTC).isoformat(),
        "dataset": args.dataset,
        "dataset_sha256": dataset_hash,
        "variant": args.variant,
        "reasoning_effort": "high",
        "source_sha256": source_before["source_sha256"],
        "harness_sha256": harness_hash,
        "harness_unchanged": harness_hash == sha256(Path(__file__).read_bytes()).hexdigest(),
        "dataset_unchanged": dataset_hash == current_dataset_hash,
        "source_unchanged": source_before["source_sha256"] == after["source_sha256"],
        "model": metadata,
        "cases": case_rows,
        "selected_cases": len(cases),
        "expected_turns": sum(len(c["turns"]) for c in cases),
        "observed_turns": len(rows),
        "not_run_case_ids": [case["id"] for case in cases
                             if case["id"] not in {row["case_id"] for row in case_rows}],
        "hard_pass_turns": sum(r["grade"]["status"] == "pass" for r in rows),
        "scenarios": {
            s: {
                "chains": sum(c["scenario"] == s for c in case_rows),
                "hard_pass_chains": sum(c["scenario"] == s and c["hard_pass"] for c in case_rows),
            }
            for s in sorted({c["scenario"] for c in cases})
        },
        "budget": budget.accounting() if args.quality_strategy else asdict(budget),
        "http_cleanup_reserve": budget.cleanup_reserve,
        "inventory_observer": observer_metadata,
        "inventory_oracle_required": args.require_inventory_oracle,
        "independent_inventory_unchanged": inventory_unchanged,
        "elapsed_seconds": time.monotonic() - started,
        "semantic_review": {"ai": "pending", "human": "pending"},
        "acceptance_decision": "pending_semantic_review",
        "stopped": stopped,
        "cost": None,
    }
    if baseline_summary:
        summary["latency_comparison"] = compare_latency(summary, baseline_summary)
    if args.quality_strategy:
        summary.update(
            quality_profile=bool(quality_metadata), quality_strategy=args.quality_strategy,
            quality_repeat=args.quality_repeat, quality_profile_metadata=quality_metadata,
            quality_initial_state_sha256=initial_state_hash,
            quality_execution={"workers": args.quality_workers,
                               "reserve_unknown_terminal_failure": args.quality_reserve_unknown},
        )
    _write(output / "summary.json", summary, secrets)
    print(json.dumps(sanitize(summary, secrets), ensure_ascii=False), flush=True)
    return (
        0
        if (
            not stopped
            and summary["source_unchanged"]
            and summary["dataset_unchanged"]
            and summary["harness_unchanged"]
            and summary["observed_turns"] == summary["expected_turns"]
            and summary["hard_pass_turns"] == summary["expected_turns"]
            and (not args.require_inventory_oracle or inventory_unchanged is True)
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
