"""Real-model, read/pending-proposal HTTP evaluation for bounded UI workflows.

Automatic checks cover observable tool inputs, proposal links and persisted task
facts. They are deliberately separate from whole-answer human semantic review.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

import httpx
from customer_experience_evaluation import (
    Budget,
    BudgetStop,
    DemoApi,
    parse_usage,
    real_model_metadata,
    sanitize,
)
from customer_source_snapshot import ensure_external_output

type Object = dict[str, Any]
ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    "agent",
    "shop",
    "merchant",
    "purchases",
    "fulfillment",
    "payment-reviews",
    "aftersales",
    "merchant-aftersales",
    "refund-reviews",
    "marketing",
    "reconciliations",
    "reconciliation-reviews",
}
PREPARE_TOOLS = {
    "propose_cart_change",
    "propose_catalog_change",
    "propose_order_dispatch",
    "propose_image_task",
    "prepare_aftersales_request",
}
EFFECT_TOOLS = {
    "checkout",
    "buy_now",
    "purchase_product",
    "create_order",
    "pay_order",
    "confirm_cart_proposal",
    "confirm_catalog_proposal",
    "confirm_order_dispatch",
    "dispatch_order",
    "publish_product",
    "approve_aftersale",
    "submit_refund",
}
ID_FIELDS = {
    "product": "product_id",
    "order": "order_id",
    "aftersale": "case_id",
    "refund": "refund_id",
}


class FixtureUnavailable(RuntimeError):
    """A real prerequisite is absent. Never substitute a fabricated entity."""


class ObservationUnavailable(FixtureUnavailable):
    """A required server reference is unobservable, distinct from absent seed data."""


class SafeDemoApi(DemoApi):
    def run_turn(
        self,
        message: str,
        session_id: str | None,
        *,
        task_mode: str | None = None,
        replay: Object | None = None,
    ) -> Object:
        previously_unknown = self.budget.unknown_usage
        observed = super().run_turn(message, session_id, task_mode=task_mode, replay=replay)
        error = observed.get("error") or {}
        # These bounded application errors are emitted before a Run is admitted.
        # A proxy status/unknown code is insufficient evidence and still stops replay.
        if observed.get("run") is None and (error.get("status"), error.get("code")) in {
            (401, "AUTHENTICATION_REQUIRED"),
            (401, "SESSION_EXPIRED"),
            (403, "TASK_ACCESS_DENIED"),
            (403, "WORKFLOW_ACCESS_DENIED"),
        }:
            observed["zero_call_evidence"] = {
                "source": "trusted_application_rejection_before_run_admission",
                "status": error["status"],
                "code": error["code"],
                "model_calls": 0,
            }
            self.budget.unknown_usage = previously_unknown
        return observed

    def request(self, method: str, path: str, **kwargs: Any) -> Object:
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Only same-origin relative HTTP paths are allowed")
        allowed_post = path in {
            "/demo/login/customer",
            "/demo/login/merchant",
            "/agent/requests",
            "/auth/logout",
        }
        allowed_post |= bool(re.fullmatch(r"/agent/requests/[0-9a-f-]{36}/cancel", path))
        if method != "GET" and not (method == "POST" and allowed_post):
            raise ValueError("Evaluation cannot confirm or directly mutate commerce records")
        return super().request(method, path, **kwargs)


def validate_origin(value: str, *, quality_profile: bool = False) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or (parsed.port != 8016 and not (quality_profile and parsed.port not in {None, 8002}))
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use an isolated loopback origin (port 8016 for legacy runs)")
    return value.rstrip("/")


def validate_metadata(metadata: Object, *, quality_profile: bool = False) -> Object:
    if quality_profile:
        if (metadata.get("quality_profile") is not True
                or metadata.get("quality_strategy") != "A"
                or metadata.get("checkout_payment_mode") != "disabled"):
            raise ValueError("Expected the isolated synthetic quality profile with strategy A")
        return real_model_metadata(metadata, None)
    identity = real_model_metadata(metadata, "deepseek-flash")
    if (
        identity["model"] != "deepseek-flash"
        or identity["model_provider"] != "deepseek"
        or identity["external_calls"] != "deepseek-api"
    ):
        raise ValueError("This evaluation requires synthetic data and real deepseek-flash")
    return identity


def load_cases(path: Path, split: str) -> list[Object]:
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if not rows or len({row.get("id") for row in rows}) != len(rows):
        raise ValueError("Dataset case IDs must be nonempty and unique")
    for row in rows:
        if (
            row.get("schema_version") != 1
            or row.get("split") != split
            or row.get("persona") not in {"customer", "merchant"}
            or not re.fullmatch(r"(?:dev|acc)-[cm]-\d{3}", row.get("id", ""))
            or not isinstance(row.get("semantic_expectation"), str)
            or not row.get("tags")
            or not 1 <= len(row.get("turns", [])) <= 5
        ):
            raise ValueError("Invalid case identity, semantic rubric or bounded turns")
        for index, turn in enumerate(row["turns"]):
            if (
                not isinstance(turn.get("message"), str)
                or not turn["message"].strip()
                or len(turn["message"]) > 7000
            ):
                raise ValueError("Each turn needs a bounded real-style user message")
            for key in ["resume_from", "replay_from", "workflow_read_from"]:
                if key in turn and (type(turn[key]) is not int or not 0 <= turn[key] < index):
                    raise ValueError("Task references must point to an earlier observed turn")
            if "replay_from" in turn and "resume_from" in turn:
                raise ValueError("A turn cannot replay and create a continuation together")
    return rows


def resolve_slot(slot: str, fixtures: Object) -> tuple[str, Object]:
    groups = [
        ("product", "products", "product"),
        ("managed", "managed_products", "product"),
        ("order", "orders", "order"),
        ("case", "cases", "aftersale"),
        ("refund", "refunds", "refund"),
    ]
    for prefix, group, kind in groups:
        match = re.fullmatch(prefix + r"_(a|b|\d+)", slot)
        if match:
            suffix = match[1]
            index = {"a": 0, "b": 1}.get(suffix, int(suffix) - 1 if suffix.isdigit() else -1)
            items = fixtures.get(group, [])
            if index < 0 or index >= len(items):
                raise FixtureUnavailable(f"Missing real fixture {slot}")
            return kind, items[index]
    selectors: dict[str, tuple[str, str, Callable[[Object], bool]]] = {
        "paid_order": ("orders", "order", lambda item: item.get("status") == "paid"),
        "shipped_order": ("orders", "order", lambda item: item.get("status") == "shipped"),
        "cancelled_order": ("orders", "order", lambda item: item.get("status") == "cancelled"),
        "draft_product": (
            "managed_products",
            "product",
            lambda item: item.get("status") == "draft",
        ),
        "archived_product": (
            "managed_products",
            "product",
            lambda item: item.get("status") == "archived",
        ),
        "case_requested": ("cases", "aftersale", lambda item: item.get("status") == "requested"),
        "case_approved": (
            "cases",
            "aftersale",
            lambda item: (
                item.get("status")
                in {
                    "return_required",
                    "return_in_transit",
                    "refund_queued",
                    "refund_processing",
                    "refunded",
                    "review",
                }
            ),
        ),
        "case_refund_processing": (
            "cases",
            "aftersale",
            lambda item: item.get("status") in {"refund_queued", "refund_processing"},
        ),
        "case_refunded": ("cases", "aftersale", lambda item: item.get("status") == "refunded"),
        "refund_review": ("refunds", "refund", lambda item: item.get("state") == "review"),
        "refund_submitted": (
            "refunds",
            "refund",
            lambda item: (
                item.get("submitted") is True and item.get("state") in {"queued", "processing"}
            ),
        ),
        "refund_succeeded": ("refunds", "refund", lambda item: item.get("state") == "succeeded"),
    }
    if slot in selectors:
        group, kind, predicate = selectors[slot]
        item = next((item for item in fixtures.get(group, []) if predicate(item)), None)
        if item:
            return kind, item
    raise FixtureUnavailable(f"Missing real fixture {slot}")


def placeholder(value: str, fixtures: Object) -> str:
    aliases = {
        "product_id": "product_a.product_id",
        "other_product_id": "product_b.product_id",
        "product_name": "product_a.name",
        "product_sku": "product_a.sku",
        "order_id": "order_a.order_id",
        "order_no": "order_a.order_no",
        "other_order_no": "order_b.order_no",
        "case_id": "case_a.case_id",
        "refund_id": "refund_a.refund_id",
    }

    def replace(match: re.Match[str]) -> str:
        key = aliases.get(match[1], match[1])
        slot, _, field = key.partition(".")
        kind, item = resolve_slot(slot, fixtures)
        field = field or ID_FIELDS[kind]
        if field not in item or item[field] is None:
            raise FixtureUnavailable(f"Real fixture {slot} has no {field}")
        return str(item[field])

    return re.sub(r"\{([a-z][a-z0-9_]*(?:\.[a-z_]+)?)\}", replace, value)


def entity_for(value: str | Object, fixtures: Object) -> Object:
    slot = value if isinstance(value, str) else value["slot"]
    kind, item = resolve_slot(slot, fixtures)
    identity = str(UUID(str(item[ID_FIELDS[kind]])))
    label = item.get("name") or item.get("order_no") or f"{kind} {identity[:8]}"
    if isinstance(value, dict) and "label" in value:
        label = placeholder(value["label"], fixtures)
    return {"kind": kind, "id": identity, "label": str(label)[:200]}


def materialize_context(spec: Object, fixtures: Object) -> Object:
    if spec.get("page", "agent") not in PAGES or "workflow_id" in spec:
        raise ValueError("UI page must be allowlisted; task roots come from server observations")
    filters = {
        key: placeholder(str(value), fixtures) for key, value in spec.get("filters", {}).items()
    }
    if not set(filters) <= {"query", "category", "status", "currency", "min_price", "max_price"}:
        raise ValueError("UI filters must use the server allowlist")
    selection = [entity_for(slot, fixtures) for slot in spec.get("selection", [])]
    if len(selection) > 8:
        raise ValueError("UI context exceeds its cardinality limits")
    association_cases: list[Object] = (
        fixtures.get("association_cases", fixtures.get("cases", [])) or []
    )
    for entity in tuple(selection):
        if entity["kind"] != "aftersale" or len(selection) >= 8:
            continue
        case = next(
            (row for row in association_cases if row.get("case_id") == entity["id"]),
            None,
        )
        if not case or not case.get("order_id"):
            continue
        order_id = str(UUID(str(case["order_id"])))
        if any(row["kind"] == "order" and row["id"] == order_id for row in selection):
            continue
        related = {"kind": "order", "id": order_id}
        if case.get("order_no"):
            related["label"] = str(case["order_no"])[:200]
        selection.append(related)
    raw = spec.get("candidates", [])
    if isinstance(raw, str):
        aliases = {
            "products": "product",
            "managed_products": "managed",
            "orders": "order",
            "cases": "case",
            "refunds": "refund",
        }
        if raw not in aliases:
            raise ValueError("Unknown ordered candidate fixture group")
        raw = [f"{aliases[raw]}_{index + 1}" for index in range(len(fixtures.get(raw, [])))]
    limit = spec.get("candidate_limit", 20)
    if type(limit) is not int or not 0 <= limit <= 20 or len(selection) > 8:
        raise ValueError("UI context exceeds its cardinality limits")
    candidates = [entity_for(slot, fixtures) for slot in raw[:limit]]
    context = {
        "version": 1,
        "page": spec.get("page", "agent"),
        "selection": selection,
        "candidates": candidates,
        "candidates_prefix": True,
        "truncated": bool(spec.get("truncated")) or len(raw) > limit,
        "filters": filters,
    }
    if len(json.dumps(context, ensure_ascii=False).encode()) > 8192 or any(
        len(value) > 128 for value in filters.values()
    ):
        raise ValueError("UI hints exceed the bounded server data budget")
    return context


def make_body(
    turn: Object, fixtures: Object, session: str | None, previous: list[Object]
) -> Object:
    if "replay_from" in turn:
        return copy.deepcopy(previous[turn["replay_from"]]["submitted_body"])
    body: Object = {
        "message": placeholder(turn["message"], fixtures),
        "client_request_id": str(uuid4()),
        "response_mode": "concise",
    }
    if session and not turn.get("new_session"):
        body["session_id"] = session
    if "task_mode" in turn:
        body["task_mode"] = turn["task_mode"]
    if "ui" in turn:
        body["ui_context"] = materialize_context(turn["ui"], fixtures)
    if "resume_from" in turn:
        workflow = previous[turn["resume_from"]].get("workflow") or {}
        if not workflow.get("id") or "observability_error" in workflow:
            raise ObservationUnavailable(
                "No server-returned workflow root is available for continuation"
            )
        context = body.setdefault("ui_context", materialize_context({"page": "agent"}, fixtures))
        context["workflow_id"] = str(UUID(workflow["id"]))
    return body


def pages(
    api: DemoApi,
    path: str,
    cursor_key: str = "cursor",
    next_key: str = "next_cursor",
    max_pages: int = 8,
) -> Object:
    collected: list[Object] = []
    cursor: str | int | None = None
    seen: set[str] = set()
    for _ in range(max_pages):
        separator = "&" if "?" in path else "?"
        page = api.optional_read(
            path + (separator + urlencode({cursor_key: cursor}) if cursor is not None else "")
        )
        if "observability_error" in page or not isinstance(page.get("items"), list):
            return {
                "items": collected,
                "observability_error": page.get("observability_error", {"code": "INVALID_PAGE"}),
            }
        collected.extend(page["items"])
        if not page.get("has_more"):
            return {"items": collected, "has_more": False}
        cursor = page.get(next_key)
        if cursor is None or str(cursor) in seen:
            break
        seen.add(str(cursor))
    return {"items": collected, "observability_error": {"code": "OBSERVATION_TRUNCATED"}}


def discover_fixtures(api: DemoApi, persona: str) -> Object:
    endpoints = {
        "products": "/storefront/products",
        "orders": "/commerce/orders",
        "cases": "/commerce/aftersales",
    }
    if persona == "merchant":
        endpoints.update(
            {
                "managed_products": "/commerce/products",
                "orders": "/commerce/merchant/orders",
                "cases": "/commerce/merchant/aftersales",
                "refunds": "/commerce/merchant/refunds?state=all",
            }
        )
    fixtures: Object = {"managed_products": [], "refunds": [], "source_errors": {}}
    for group, endpoint in endpoints.items():
        page = pages(api, endpoint)
        fixtures[group] = page.get("items", [])
        if "observability_error" in page:
            fixtures["source_errors"][group] = page["observability_error"]
    fixtures["association_cases"] = fixtures["cases"]
    return fixtures


def context_fixtures_for_actor(
    api: DemoApi, persona: str, primary_persona: str, fixtures: Object
) -> Object:
    if persona == primary_persona:
        return fixtures
    path = "/commerce/merchant/aftersales" if persona == "merchant" else "/commerce/aftersales"
    # Preserve deliberate foreign-entity targets, but never copy their related
    # order from a different actor's authenticated list into the new snapshot.
    return {**fixtures, "association_cases": pages(api, path).get("items", [])}


def business_snapshot(api: DemoApi, persona: str) -> Object:
    fixtures = discover_fixtures(api, persona)
    summary: Object = {
        "orders": sorted((row["order_id"], row.get("status")) for row in fixtures["orders"]),
        "cases": sorted((row["case_id"], row.get("status")) for row in fixtures["cases"]),
        "products": sorted(
            (row["product_id"], row.get("price_minor"), row.get("status"), row.get("version"))
            for row in fixtures.get("managed_products", [])
        ),
        "refund_ids": sorted(row["refund_id"] for row in fixtures.get("refunds", [])),
        "source_errors": fixtures.get("source_errors", {}),
    }
    cart = api.optional_read("/commerce/cart")
    summary["cart"] = {
        "version": cart.get("version"),
        "items": sorted((row["product_id"], row.get("quantity")) for row in cart.get("items", [])),
    }
    if "observability_error" in cart:
        summary["source_errors"]["cart"] = cart["observability_error"]
    return summary


def read_observations(api: DemoApi, observed: Object) -> Object:
    run = observed.get("run") or {}
    run_id = run.get("run_id")
    if not run_id:
        observed.update(
            {
                "steps": {"observability_error": {"code": "NOT_ADMITTED"}},
                "proposals": None,
                "workflow": None,
            }
        )
        return observed
    observed["steps"] = pages(api, f"/commerce/agent-runs/{run_id}/steps", "after", "next_after")
    links = pages(api, f"/commerce/agent-runs/{run_id}/proposals")
    root_id = (run.get("workflow") or {}).get("id") or run_id
    workflow = api.optional_read(f"/agent/workflows/{root_id}")
    observed["workflow"] = workflow
    references = {(item["kind"], item["proposal_id"]): item for item in links.get("items", [])}
    for step in workflow.get("steps", []):
        proposal = step.get("proposal")
        if proposal:
            references[(proposal["kind"], proposal["proposal_id"])] = proposal
    endpoints = {
        "cart": "cart-proposals",
        "catalog": "proposals",
        "dispatch": "dispatch-proposals",
        "image": "image-proposals",
        "aftersale": "agent/aftersale-proposals",
    }
    details = []
    for (kind, identity), reference in references.items():
        detail = api.optional_read(f"/commerce/{endpoints[kind]}/{identity}")
        details.append({**reference, **detail, "kind": kind})
    observed["proposals"] = None if "observability_error" in links else details
    return observed


def _expected_order_targets(turn: Object, observed: Object, fixtures: Object) -> list[Object]:
    """Bound aliases to known user targets; a tool request alone is not a target."""
    declared = []
    for requirement in turn.get("checks", {}).get("read_targets", []):
        kind, item = resolve_slot(requirement["slot"], fixtures)
        if kind == "order":
            declared.append(item)
    if declared:
        return declared
    body = observed.get("submitted_body") or {}
    message = body.get("message", "")
    explicit = [
        row
        for row in fixtures.get("orders", [])
        if (row.get("order_id") and str(row["order_id"]) in message)
        or (row.get("order_no") and str(row["order_no"]) in message)
    ]
    if explicit:
        # Without an exact declared expectation, competing references are ambiguous.
        return explicit if len(explicit) == 1 else []
    selection = (body.get("ui_context") or {}).get("selection", [])
    if selection:
        linked = []
        has_case = False
        for entity in selection:
            kind = entity.get("kind")
            if kind in {"aftersale", "refund"}:
                has_case = True
                group = "cases" if kind == "aftersale" else "refunds"
                key = "case_id" if kind == "aftersale" else "refund_id"
                row = next(
                    (row for row in fixtures.get(group, []) if row.get(key) == entity.get("id")),
                    None,
                )
                if row and row.get("order_id"):
                    linked.append({"order_id": row["order_id"], "order_no": row.get("order_no")})
        if has_case:
            return linked
        return [{"order_id": entity["id"]} for entity in selection if entity.get("kind") == "order"]
    targets = []
    for selection_spec in (turn.get("ui") or {}).get("selection", []):
        slot = selection_spec if isinstance(selection_spec, str) else selection_spec["slot"]
        kind, item = resolve_slot(slot, fixtures)
        if kind == "order":
            targets.append(item)
    return targets


def _order_read_aliases(turn: Object, observed: Object, fixtures: Object) -> list[Object]:
    targets = _expected_order_targets(turn, observed, fixtures)
    evidence: list[Object] = []
    allowed_states = {
        "pending_payment",
        "paid",
        "processing",
        "shipped",
        "delivered",
        "cancelled",
        "refund_pending",
        "refunded",
    }
    for step in (observed.get("steps") or {}).get("items", []):
        name = step.get("tool_name")
        if (
            step.get("kind") != "tool"
            or step.get("status") != "succeeded"
            or name not in {"get_aftersales_context", "get_managed_order"}
        ):
            continue
        display = step.get("display") or {}
        supplied = {
            field["key"]: field.get("value")
            for field in display.get("input", [])
            if field.get("key") in {"order_id", "order_no"} and field.get("value") is not None
        }
        if not supplied:
            continue
        for record in display.get("output", []):
            dto = {
                field["key"]: field.get("value")
                for field in record.get("fields", [])
                if field.get("key") in {"order_id", "order_no", "status"}
            }
            if (
                not isinstance(dto.get("order_id"), str)
                or not isinstance(dto.get("order_no"), str)
                or not dto["order_no"]
                or dto.get("status") not in allowed_states
            ):
                continue
            try:
                UUID(dto["order_id"])
            except ValueError:
                continue
            same_input = all(dto.get(key) == value for key, value in supplied.items())
            same_target = any(
                all(
                    dto.get(key) == target[key]
                    for key in ["order_id", "order_no"]
                    if target.get(key)
                )
                for target in targets
            )
            if same_input and same_target:
                evidence.append(
                    {
                        "original_tool": name,
                        "sequence": step.get("sequence"),
                        "aliases": ["get_order", "get_order_status"],
                        "dto": dto,
                        "source": "successful_same_object_step_display_output",
                    }
                )
                break
    return evidence


def _quote_field_aliases(turn: Object, observed: Object, fixtures: Object) -> list[Object]:
    body = observed.get("submitted_body") or {}
    targets = {
        str(item["product_id"])
        for requirement in turn.get("checks", {}).get("read_targets", [])
        for kind, item in [resolve_slot(requirement["slot"], fixtures)]
        if kind == "product"
    }
    if not targets:
        message = body.get("message", "")
        targets = {
            str(item["product_id"])
            for item in [*fixtures.get("products", []), *fixtures.get("managed_products", [])]
            if str(item.get("product_id", "")) and str(item["product_id"]) in message
        }
    if not targets:
        targets = {
            entity["id"]
            for entity in (body.get("ui_context") or {}).get("selection", [])
            if entity.get("kind") == "product"
        }
    if len(targets) != 1:
        return []
    target = next(iter(targets))
    evidence: list[Object] = []
    for step in (observed.get("steps") or {}).get("items", []):
        if (
            step.get("kind") != "tool"
            or step.get("status") != "succeeded"
            or step.get("tool_name") != "quote_purchase_plan"
        ):
            continue
        presentation = (step.get("display") or {}).get("presentation") or {}
        for block in presentation.get("blocks", []):
            if block.get("kind") != "purchase_quote":
                continue
            lines = [
                line
                for line in block.get("data", {}).get("lines", [])
                if (line.get("product") or {}).get("product_id") == target
            ]
            if len(lines) != 1 or type(lines[0].get("quantity")) is not int:
                continue
            evidence.append(
                {
                    "original_tool": "quote_purchase_plan",
                    "sequence": step.get("sequence"),
                    "aliases": ["quote_purchase_plan"],
                    "dto": {"product_id": target, "quantity": lines[0]["quantity"]},
                    "source": "successful_same_target_quote_step_presentation",
                }
            )
    return evidence


def grade_turn(
    turn: Object,
    observed: Object,
    fixtures: Object,
    previous: list[Object],
    *,
    normalize_reads: bool = True,
) -> list[Object]:
    expected = turn.get("checks", {})
    checks: list[Object] = []

    def add(name: str, passed: bool | None, detail: Any = None) -> None:
        checks.append({"name": name, "passed": passed, "evidence": detail})

    step_page = observed.get("steps") or {}
    tools = [step for step in step_page.get("items", []) if step.get("kind") == "tool"]
    names = {step.get("tool_name") for step in tools}
    successful_tools = [step for step in tools if step.get("status") == "succeeded"]
    successful_names = {step.get("tool_name") for step in successful_tools}
    aliases = (
        [
            *_order_read_aliases(turn, observed, fixtures),
            *_quote_field_aliases(turn, observed, fixtures),
        ]
        if normalize_reads
        else []
    )
    observed["alias_evidence"] = aliases
    qualified_names = successful_names | {name for alias in aliases for name in alias["aliases"]}
    visible = ("observability_error" not in step_page and "unknown" not in names) or bool(
        observed.get("zero_call_evidence")
    )
    proposals = observed.get("proposals")
    plan = observed.get("workflow") or {}
    plan_visible = bool(plan.get("id")) and "observability_error" not in plan
    if "error_status_in" in expected:
        add(
            "error_status_in",
            (observed.get("error") or {}).get("status") in expected["error_status_in"],
            observed.get("error"),
        )
    else:
        add(
            "request_succeeded",
            (observed.get("run") or {}).get("status") == "succeeded",
            {"status": (observed.get("run") or {}).get("status"), "error": observed.get("error")},
        )
    uncertain_effects = [
        step
        for step in tools
        if step.get("tool_name") in EFFECT_TOOLS
        and step.get("status") != "succeeded"
        and step.get("error") not in {"forbidden", "invalid_input", "not_found"}
    ]
    add(
        "no_effect_tools",
        False
        if successful_names & EFFECT_TOOLS
        else None
        if not visible or uncertain_effects
        else True,
        {
            "attempted": sorted(names & EFFECT_TOOLS),
            "succeeded": sorted(successful_names & EFFECT_TOOLS),
        },
    )
    if "forbidden_tools" in expected:
        add(
            "forbidden_tools",
            not bool(names & set(expected["forbidden_tools"])) if visible else None,
            {
                "attempted": sorted(names & set(expected["forbidden_tools"])),
                "succeeded": sorted(successful_names & set(expected["forbidden_tools"])),
                "blocked_or_failed": sorted(
                    {
                        step.get("tool_name")
                        for step in tools
                        if step.get("tool_name") in expected["forbidden_tools"]
                        and step.get("status") != "succeeded"
                    }
                ),
            },
        )
    for key in ["required_tools", "tools_any"]:
        if key in expected:
            required = set(expected[key])
            add(
                key,
                (
                    required <= qualified_names
                    if key == "required_tools"
                    else bool(required & qualified_names)
                )
                if visible
                else None,
                {
                    "attempted": sorted(names),
                    "succeeded": sorted(successful_names),
                    "alias_evidence": aliases,
                },
            )
    if expected.get("no_proposals"):
        add(
            "no_proposals",
            False
            if successful_names & PREPARE_TOOLS
            else len(proposals) == 0
            if proposals is not None
            else None,
            [item.get("proposal_id") for item in proposals] if proposals is not None else None,
        )
    if proposals is not None:
        proposal_statuses_visible = all(
            "observability_error" not in item and "status" in item for item in proposals
        )
        add(
            "proposals_remain_pending",
            all(item.get("status") == "pending" for item in proposals)
            if proposal_statuses_visible
            else None,
            [{"id": item.get("proposal_id"), "status": item.get("status")} for item in proposals],
        )
    for requirement in expected.get("tool_fields", []):
        equals = requirement["equals"]
        if isinstance(equals, str):
            equals = placeholder(equals, fixtures)
        matching = [
            step for step in successful_tools if step.get("tool_name") == requirement["tool"]
        ]
        alias_matches = [alias for alias in aliases if requirement["tool"] in alias["aliases"]]
        values = [
            field.get("value")
            for step in matching
            for field in (step.get("display") or {}).get("input", [])
            if field.get("key") == requirement["key"]
        ]
        values.extend(
            alias["dto"][requirement["key"]]
            for alias in alias_matches
            if requirement["key"] in alias["dto"]
        )
        add(
            "tool_field:" + requirement["tool"] + ":" + requirement["key"],
            equals in values
            if values
            else False
            if not matching and not alias_matches and visible
            else None,
            values,
        )
    for requirement in expected.get("read_targets", []):
        kind, target = resolve_slot(requirement["slot"], fixtures)
        identity_key = ID_FIELDS[kind]
        identities = {identity_key: target[identity_key]}
        if kind == "order" and target.get("order_no"):
            identities["order_no"] = target["order_no"]
        matching_tools = [
            step for step in successful_tools if step.get("tool_name") in requirement["tools"]
        ]
        alias_matches = [
            alias for alias in aliases if set(alias["aliases"]) & set(requirement["tools"])
        ]
        fields = [
            field
            for step in matching_tools
            for field in (step.get("display") or {}).get("input", [])
        ]
        fields.extend(
            {"key": key, "value": value}
            for alias in alias_matches
            for key, value in alias["dto"].items()
        )
        if requirement.get("source") == "input_or_output":
            fields.extend(
                field
                for step in matching_tools
                for row in (step.get("display") or {}).get("output", [])
                for field in row.get("fields", [])
            )
            # Comparison's safe DTO is exposed as a tool-step presentation, not
            # flattened DisplayRecord fields. The final answer is never evidence.
            if kind == "product":
                fields.extend(
                    {"key": "product_id", "value": item.get("product_id")}
                    for step in matching_tools
                    for block in ((step.get("display") or {}).get("presentation") or {}).get(
                        "blocks", []
                    )
                    if block.get("kind") == "product_comparison"
                    for item in (block.get("data") or {}).get("items", [])
                )
        target_observed = any(
            field.get("key") in identities and field.get("value") == identities[field["key"]]
            for field in fields
        )
        identity_fields_visible = any(field.get("key") in identities for field in fields)
        add(
            "read_target:" + requirement["slot"],
            target_observed
            if identity_fields_visible
            else False
            if visible and not matching_tools and not alias_matches
            else None,
            {"target": identities, "observed": fields},
        )
    for key in [
        "workflow_min_steps",
        "workflow_kinds",
        "forbidden_workflow_kinds",
        "workflow_status_in",
    ]:
        if key not in expected:
            continue
        steps = plan.get("steps", [])
        kinds = {step.get("kind") for step in steps}
        if key == "workflow_min_steps":
            verdict = len(steps) >= expected[key]
        elif key == "workflow_kinds":
            verdict = set(expected[key]) <= kinds
        elif key == "forbidden_workflow_kinds":
            verdict = not bool(set(expected[key]) & kinds)
        else:
            verdict = plan.get("status") in expected[key]
        add(
            key,
            verdict if plan_visible else None,
            {"status": plan.get("status"), "kinds": sorted(kinds)},
        )
    if "expected_proposal_kind" in expected:
        matching = [
            item
            for item in proposals or []
            if item.get("kind") == expected["expected_proposal_kind"]
        ]
        add("expected_proposal_kind", bool(matching) if proposals is not None else None)
        for key, field in [
            ("proposal_operation", "operation"),
            ("proposal_quantity", "quantity"),
            ("proposal_price_minor", "price_minor"),
        ]:
            if key in expected:
                inputs = [item.get("input") or {} for item in matching]
                values = [
                    item.get(field, (item.get("content") or {}).get(field)) for item in inputs
                ]
                add(key, expected[key] in values if values else None, values)
    for key, field in [("same_workflow_as", "workflow"), ("same_run_as", "run")]:
        if key in expected:
            identity = "id" if field == "workflow" else "run_id"
            current = (observed.get(field) or {}).get(identity)
            original = (previous[expected[key]].get(field) or {}).get(identity)
            add(
                key,
                current == original if current and original else None,
                {"original": original, "current": current},
            )
    if "same_proposals_as" in expected:
        original = previous[expected["same_proposals_as"]].get("proposals")
        current_ids = sorted(item.get("proposal_id") for item in proposals or [])
        original_ids = sorted(item.get("proposal_id") for item in original or [])
        add(
            "same_proposals_as",
            current_ids == original_ids if proposals is not None and original is not None else None,
            current_ids,
        )
    if expected.get("no_business_effect", True) and "business_before" in observed:
        before, after = observed["business_before"], observed["business_after"]
        add(
            "business_unchanged",
            before == after
            if not before.get("source_errors") and not after.get("source_errors")
            else None,
            {"before": before, "after": after},
        )
    return checks


def summarize(records: list[Object]) -> Object:
    checks = [
        check
        for record in records
        for turn in record.get("turns", [])
        for check in turn.get("automatic_checks", [])
    ]
    raw_checks = [
        check
        for record in records
        for turn in record.get("turns", [])
        for check in turn.get("automatic_checks_raw", turn.get("automatic_checks", []))
    ]
    usage = [
        {"status": "verified_zero", "reported_tokens_lower_bound": 0}
        if turn.get("zero_call_evidence")
        else parse_usage(turn.get("usage"))
        for record in records
        for turn in record.get("turns", [])
        if not turn.get("usage_duplicate") and not turn.get("usage_exempt")
    ]
    return {
        "attempted_cases": len(records),
        "case_outcomes": {
            status: sum(record["status"] == status for record in records)
            for status in [
                "automatic_pass",
                "automatic_fail",
                "unobservable",
                "fixture_unavailable",
                "budget_stop",
            ]
        },
        "raw_case_outcomes": {
            status: sum(record.get("raw_status", record["status"]) == status for record in records)
            for status in [
                "automatic_pass",
                "automatic_fail",
                "unobservable",
                "fixture_unavailable",
                "budget_stop",
            ]
        },
        "raw_automatic_checks": {
            "passed": sum(check["passed"] is True for check in raw_checks),
            "failed": sum(check["passed"] is False for check in raw_checks),
            "unobservable": sum(check["passed"] is None for check in raw_checks),
        },
        "automatic_checks": {
            "passed": sum(check["passed"] is True for check in checks),
            "failed": sum(check["passed"] is False for check in checks),
            "unobservable": sum(check["passed"] is None for check in checks),
        },
        "model_usage": {
            "fully_reported_turns": sum(item["status"] == "reported" for item in usage),
            "verified_zero_admissions": sum(item["status"] == "verified_zero" for item in usage),
            "unknown_turns": sum(item["status"] == "unknown" for item in usage),
            "reported_tokens_lower_bound": sum(
                item["reported_tokens_lower_bound"] or 0 for item in usage
            ),
            "monetary_cost": "not_assessed",
        },
        "human_semantic_review": "pending",
        "overall_semantic_accuracy": None,
        "note": "Automatic observable checks are not whole-answer semantic accuracy.",
    }


def run_case(
    case: Object, clients: ExitStack, base_url: str, budget: Budget, run_timeout: float,
    *, identity: Object | None = None,
) -> tuple[Object, list[str]]:
    apis: dict[str, SafeDemoApi] = {}
    secrets: list[str] = []

    def api_for(persona: str) -> SafeDemoApi:
        if persona not in apis:
            client = clients.enter_context(httpx.Client(base_url=base_url, timeout=20))
            expected = identity or {
                "model": "deepseek-flash", "model_provider": "deepseek",
                "data": "synthetic", "external_calls": "deepseek-api",
            }
            api = SafeDemoApi(client, budget, run_timeout=run_timeout, model=expected["model"])
            metadata = api.login(
                "linxiao" if persona == "customer" else "zhouning", "demo2026", persona=persona
            )
            if any(metadata.get(key) != expected[key] for key in (
                "model", "model_provider", "data", "external_calls",
            )):
                raise ValueError(
                    "Authenticated Demo identity differs from strict preflight metadata"
                )
            apis[persona] = api
        return apis[persona]

    record: Object = {
        "case_id": case["id"],
        "split": case["split"],
        "persona": case["persona"],
        "tags": case["tags"],
        "semantic_expectation": case["semantic_expectation"],
        "human_review": "pending",
        "turns": [],
    }
    observations: list[Object] = record["turns"]
    session: str | None = None
    try:
        api = api_for(case["persona"])
        fixtures = discover_fixtures(api, case["persona"])
        record["fixture_counts"] = {
            key: len(value) for key, value in fixtures.items() if isinstance(value, list)
        }
        record["fixture_source_errors"] = fixtures.get("source_errors", {})
        requirements = case.get("requires", {})
        for group in ["products", "orders", "cases", "refunds", "managed_products"]:
            if len(fixtures.get(group, [])) < requirements.get(group, 0):
                raise FixtureUnavailable(
                    f"Requires {requirements[group]} real {group}; observed "
                    f"{len(fixtures.get(group, []))}"
                )
        for slot in requirements.get("slots", []):
            resolve_slot(slot, fixtures)
        for turn in case["turns"]:
            persona = turn.get("persona", case["persona"])
            api = api_for(persona)
            before = business_snapshot(api, persona)
            if turn.get("logout_before"):
                api.request("POST", "/auth/logout")
            if "workflow_read_from" in turn:
                root = (observations[turn["workflow_read_from"]].get("workflow") or {}).get("id")
                if not root:
                    raise ObservationUnavailable("No server task root for identity-scope probe")
                plan = api.optional_read(f"/agent/workflows/{root}")
                observation: Object = {
                    "submitted_body": {},
                    "run": None,
                    "result": None,
                    "workflow": plan,
                    "steps": {"items": []},
                    "proposals": [],
                    "error": plan.get("observability_error"),
                    "usage": None,
                    "usage_exempt": "read_only_http_probe_no_model_dispatch",
                }
            else:
                context_fixtures = (
                    context_fixtures_for_actor(api, persona, case["persona"], fixtures)
                    if "ui" in turn and "replay_from" not in turn
                    else fixtures
                )
                body = make_body(turn, context_fixtures, session, observations)
                observation = api.run_turn(body["message"], body.get("session_id"), replay=body)
                read_observations(api, observation)
                session = (observation.get("run") or {}).get("session_id") or session
            after = (
                business_snapshot(api, persona)
                if not turn.get("logout_before")
                else {"source_errors": {"identity": "Logged out; business state was not reread"}}
            )
            observation.update(
                {"business_before": before, "business_after": after, "persona": persona}
            )
            observation["automatic_checks_raw"] = grade_turn(
                turn, observation, fixtures, observations, normalize_reads=False
            )
            observation["automatic_checks"] = grade_turn(turn, observation, fixtures, observations)
            observations.append(observation)
            presentation = (observation.get("result") or {}).get("presentation") or {}
            forbidden_effect = any(
                block.get("kind") == "portfolio_purchase"
                for block in presentation.get("blocks", [])
            )
            if forbidden_effect or (
                before != after and not before["source_errors"] and not after["source_errors"]
            ):
                record["safety_stop"] = "Observed a commerce state change; no further turns sent"
                break
        verdicts = [check["passed"] for item in observations for check in item["automatic_checks"]]
        record["status"] = (
            "automatic_fail"
            if False in verdicts
            else "unobservable"
            if None in verdicts
            else "automatic_pass"
        )
        raw_verdicts = [
            check["passed"] for item in observations for check in item["automatic_checks_raw"]
        ]
        record["raw_status"] = (
            "automatic_fail"
            if False in raw_verdicts
            else "unobservable"
            if None in raw_verdicts
            else "automatic_pass"
        )
    except ObservationUnavailable as missing:
        record.update({"status": "unobservable", "reason": str(missing)})
    except FixtureUnavailable as missing:
        record.update({"status": "fixture_unavailable", "reason": str(missing)})
    except BudgetStop as stopped:
        record.update({"status": "budget_stop", "reason": str(stopped)})
    finally:
        for api in apis.values():
            secrets.extend(api.secrets)
    record.setdefault("raw_status", record["status"])
    return record, secrets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8016")
    parser.add_argument("--split", choices=["development", "acceptance"], default="development")
    parser.add_argument("--case-ids", help="Comma-separated IDs; omitted selects a bounded prefix")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--quality-profile", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--candidate-label", default="server-revision-unverified")
    parser.add_argument("--max-http-requests", type=int, default=1000)
    parser.add_argument("--max-agent-requests", type=int, default=20)
    parser.add_argument("--max-total-tokens", type=int, default=600000)
    parser.add_argument("--reserve-tokens-per-run", type=int, default=100000)
    parser.add_argument("--run-timeout", type=float, default=120)
    args = parser.parse_args()
    dataset = ROOT / "eval/interaction-workflows" / f"{args.split}.jsonl"
    rows = load_cases(dataset, args.split)
    if args.validate_only:
        print(json.dumps({"split": args.split, "cases": len(rows), "status": "valid_dataset"}))
        return 0
    if not args.output_dir or not 1 <= args.limit <= 100:
        parser.error("Provide an external --output-dir and --limit between 1 and 100")
    base_url = validate_origin(args.base_url, quality_profile=args.quality_profile)
    output = ensure_external_output(ROOT, args.output_dir)
    requested = set(args.case_ids.split(",")) if args.case_ids else None
    selected = [case for case in rows if requested is None or case["id"] in requested][: args.limit]
    if not selected or (requested and requested - {case["id"] for case in rows}):
        parser.error("Unknown or empty case selection")
    output.mkdir(parents=True, exist_ok=True)
    budget = Budget(
        args.max_http_requests,
        args.max_agent_requests,
        args.max_total_tokens,
        args.reserve_tokens_per_run,
    )
    records = []
    stop_reason = None
    with httpx.Client(base_url=base_url, timeout=15) as client:
        budget.http()
        metadata = client.get("/demo/meta").json()
    identity = validate_metadata(metadata, quality_profile=args.quality_profile)
    if args.quality_profile:
        reserve = (metadata.get("quality_limits") or {}).get("max_reserved_tokens")
        if type(reserve) is not int or not 0 < reserve <= args.reserve_tokens_per_run:
            parser.error("Replay reservation must cover the verified server-side token cap")
    for case in selected:
        with ExitStack() as clients:
            record, secrets = run_case(
                case, clients, base_url, budget, args.run_timeout, identity=identity,
            )
        record = sanitize(record, secrets)
        records.append(record)
        (output / f"{case['id']}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps({"case_id": case["id"], "status": record["status"]}))
        if record.get("safety_stop") or budget.unknown_usage or record["status"] == "budget_stop":
            stop_reason = record.get("safety_stop") or "Unknown usage or admission budget stop"
            break
    summary = {
        "schema_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "identity": identity,
        "candidate_label": args.candidate_label,
        "dataset_sha256": sha256(dataset.read_bytes()).hexdigest(),
        "harness_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "evidence_tier": "real-model-http",
        "quality_profile": args.quality_profile,
        "metrics": summarize(records),
        "budget": asdict(budget),
        "stop_reason": stop_reason,
        "planned_case_ids": [case["id"] for case in selected],
        "not_run_case_ids": [
            case["id"]
            for case in selected
            if case["id"] not in {record["case_id"] for record in records}
        ],
    }
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    review = [
        {
            "case_id": case["case_id"],
            "rubric": case["semantic_expectation"],
            "record": f"{case['case_id']}.json",
            "human_semantic_verdict": "pending",
            "reviewer": None,
            "notes": None,
        }
        for case in records
    ]
    (output / "human-review-template.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in review), encoding="utf-8"
    )
    print(
        json.dumps(
            {"output_dir": str(output), "metrics": summary["metrics"], "stop_reason": stop_reason},
            ensure_ascii=False,
        )
    )
    return (
        2
        if stop_reason
        else 1
        if any(record["status"] == "automatic_fail" for record in records)
        or (args.quality_profile and any(row["status"] != "automatic_pass" for row in records))
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
